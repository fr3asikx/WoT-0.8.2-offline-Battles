# -*- coding: utf-8 -*-
from __future__ import absolute_import
import cPickle
import functools
import random
import time
import zlib

import AccountCommands
import BigWorld
import game
import items
from debug_utils import LOG_CURRENT_EXCEPTION
from items import ITEM_TYPE_INDICES, vehicles

from gui.mods.offhangar import career
from gui.mods.offhangar._constants import REQUEST_CALLBACK_TIME
from gui.mods.offhangar.command_router import RequestResult
from gui.mods.offhangar.data import (
	getOfflineInventory,
	getOfflineStats,
	getOfflineQuestsProgress,
	getOfflineShopItems
)
from gui.mods.offhangar.logging import LOG_DEBUG
from gui.mods.offhangar.offline_battle import (
	schedule_random_battle_flow_after_enqueue,
	start_offline_random_from_hangar,
)
from gui.mods.offhangar.session_guards import normalize_offline_stats
from gui.mods.offhangar.state import save_item_state, save_vehicle_state


def _resolve_cmd(name, fallback):
	return getattr(AccountCommands, name, fallback)


_ACCOUNT_CMD_INDEX = {}

# Core sync/shop/stat commands.
CMD_REQ_SERVER_STATS = _resolve_cmd('CMD_REQ_SERVER_STATS', 100)
CMD_COMPLETE_TUTORIAL = _resolve_cmd('CMD_COMPLETE_TUTORIAL', None)
CMD_SYNC_DATA = _resolve_cmd('CMD_SYNC_DATA', None)
CMD_SYNC_SHOP = _resolve_cmd('CMD_SYNC_SHOP', None)
CMD_SYNC_DOSSIERS = _resolve_cmd('CMD_SYNC_DOSSIERS', None)
CMD_SET_LANGUAGE = _resolve_cmd('CMD_SET_LANGUAGE', 105)

# Battle pipeline (0.8.x may miss some symbolic names, so keep numeric fallback).
CMD_ENQUEUE_RANDOM = _resolve_cmd('CMD_ENQUEUE_RANDOM', 202)
# 0.8.2 has NEITHER name, and the old numeric fallbacks (203/204) landed on real
# command ids - CMD_FREE_XP_CONV=203 and CMD_PREMIUM=204 (AccountCommands.py:40-44).
# Buying premium was therefore answered by handle_prebattle with a bare _success(),
# and the dialog died natively (0xC0000005 @ 0x00C66B43, log 06.10 12:32). None means
# "this client has no such command" and the registration below is then skipped.
CMD_PREBATTLE_ACTION = _resolve_cmd('CMD_PREBATTLE_ACTION', None)
CMD_ARENA_LIST = _resolve_cmd('CMD_ARENA_LIST', None)
CMD_REQ_QUEUE_INFO = _resolve_cmd('CMD_REQ_QUEUE_INFO', 502)

# Hangar fitting/shop commands used by 0.8.2. Symbolic names are preferred when
# present; numeric fallbacks match the values observed in python.log.
# NOTE: Actual values confirmed from python.log:
#   CMD_BUY_ITEM=302, CMD_BUY_AND_EQUIP_ITEM=308, CMD_EQUIP=101,
#   CMD_EQUIP_OPTDEV=102, CMD_EQUIP_SHELLS=103, CMD_EQUIP_EQS=104,
#   CMD_SET_AND_FILL_LAYOUTS=108, CMD_VEH_SETTINGS=107
CMD_BUY_ITEM = _resolve_cmd('CMD_BUY_ITEM', 302)
CMD_BUY_AND_EQUIP_ITEM = _resolve_cmd('CMD_BUY_AND_EQUIP_ITEM', 308)
CMD_EQUIP = _resolve_cmd('CMD_EQUIP', None)
CMD_EQUIP_OPTDEV = _resolve_cmd('CMD_EQUIP_OPTDEV', None)
CMD_EQUIP_SHELLS = _resolve_cmd('CMD_EQUIP_SHELLS', None)
CMD_EQUIP_EQS = _resolve_cmd('CMD_EQUIP_EQS', None)
CMD_SET_AND_FILL_LAYOUTS = _resolve_cmd('CMD_SET_AND_FILL_LAYOUTS', None)
CMD_TMAN_ADD_SKILL = _resolve_cmd('CMD_TMAN_ADD_SKILL', 151)
CMD_TMAN_DROP_SKILLS = _resolve_cmd('CMD_TMAN_DROP_SKILLS', 152)
CMD_VEH_CAMOUFLAGE = _resolve_cmd('CMD_VEH_CAMOUFLAGE', 120)
CMD_VEH_HORN = _resolve_cmd('CMD_VEH_HORN', 121)
CMD_VEH_EMBLEM = _resolve_cmd('CMD_VEH_EMBLEM', 122)
CMD_VEH_INSCRIPTION = _resolve_cmd('CMD_VEH_INSCRIPTION', 123)
CMD_VEH_SETTINGS = _resolve_cmd('CMD_VEH_SETTINGS', 107)


def handle_customization(fake_server, requestID, cmd, args):
	try:
		from gui.mods.offhangar.data import getOfflineInventory
		import time
		import AccountCommands
		import items.vehicles as iv
		from debug_utils import LOG_CURRENT_EXCEPTION
		
		arr = args[0] if (isinstance(args, tuple) and len(args) == 1) else args
		vehInvID = arr[1]

		# Work on the SAME live inventory dict the fitting handlers use.
		# This used to regenerate a fresh copy via getOfflineInventory(): the
		# camo landed only there, so the next equip/module install (which reads
		# the live dict) rebuilt the descriptor WITHOUT the camo and persisted
		# it - 'equip camouflage, then install equipment -> camo resets'.
		inv = _get_inventory_data()
		if inv is None:
			inv = getOfflineInventory().get('inventory', {})
		compDescrs = inv.setdefault(ITEM_TYPE_INDICES['vehicle'], {}).setdefault('compDescr', {})

		if vehInvID not in compDescrs:
			return _success()

		vd = iv.VehicleDescr(compDescrs[vehInvID])
		now = int(time.time())

		if cmd == getattr(AccountCommands, 'CMD_VEH_CAMOUFLAGE', 120):
			vd.setCamouflage(arr[2], arr[3], now, arr[4])
		elif cmd == getattr(AccountCommands, 'CMD_VEH_INSCRIPTION', 123) or len(arr) == 6:
			vd.setPlayerInscription(arr[2], arr[3], now, arr[4], arr[5])
		elif cmd == getattr(AccountCommands, 'CMD_VEH_EMBLEM', 122) or len(arr) == 5:
			vd.setPlayerEmblem(arr[2], arr[3], now, arr[4])

		compDescrs[vehInvID] = vd.makeCompactDescr()
		from gui.mods.offhangar.state import save_vehicle_state
		save_vehicle_state(inv, vehInvID)

		diff = {'inventory': {ITEM_TYPE_INDICES['vehicle']: {'compDescr': {vehInvID: compDescrs[vehInvID]}}}}
		return _success_with_update(diff)
	except Exception:
		from debug_utils import LOG_CURRENT_EXCEPTION
		LOG_CURRENT_EXCEPTION()
		return RequestResult(0, 'Exception', None)


_VEHICLE_MODULE_TYPES = set(
	ITEM_TYPE_INDICES[name]
	for name in (
		'vehicleChassis',
		'vehicleEngine',
		'vehicleRadio',
		'vehicleTurret',
		'vehicleGun'
	)
	if name in ITEM_TYPE_INDICES
)




def _pack_stream(requestID, data):
	data = zlib.compress(cPickle.dumps(data))
	desc = cPickle.dumps((len(data), zlib.crc32(data)))
	return functools.partial(game.onStreamComplete, requestID, desc, data)


def _offh_deny_purchase_cfg():
	"""True when money commands may be refused instead of answered with a false success.

	Flag `offline_deny_purchase_commands`, shipped default false = today's behaviour.
	"""
	try:
		from gui.mods.offhangar._constants import CONFIG_OPTIONS
		return bool(CONFIG_OPTIONS.get('offline_deny_purchase_commands', False))
	except Exception:
		return False


def _unavailable(errorStr='OFFLINE'):
	return RequestResult(AccountCommands.RES_NOT_AVAILABLE, errorStr, None)



def handle_buy_premium(fake_server, requestID, cmd, args):
	"""CMD_PREMIUM (204): Purchase or extend Premium Account for 1, 3, 7, 30, 180, or 360 days."""
	try:
		arr = args[0] if len(args) == 1 and isinstance(args[0], (list, tuple)) else args
		days = 30
		_prem_prices = {1: 250, 3: 650, 7: 1250, 30: 2500, 180: 13500, 360: 24000}
		for _v in (arr or ()):
			try:
				_iv = int(round(float(_v)))
				if _iv in _prem_prices:
					days = _iv
					break
			except Exception:
				pass
		cost = _prem_prices.get(days, 2500)
		if career.is_active():
			# a career pays with gold it really has (the code below never checks)
			from gui.mods.offhangar.state import get_account_premium_state
			if get_account_premium_state()['gold'] < cost:
				return _unavailable('NOT_ENOUGH_GOLD')
		now_ts = int(time.time())
		new_gold = 1000000
		new_attrs = 65535
		new_expiry = now_ts + int(days) * 86400
		try:
			st_all = getOfflineStats()
			st_sec = st_all.get('stats', {})
			ac_sec = st_all.get('account', {})
			cur_gold = int(st_sec.get('gold', ac_sec.get('gold', 1000000)) or 1000000)
			new_gold = max(0, cur_gold - cost)
			st_sec['gold'] = new_gold
			ac_sec['gold'] = new_gold
			cur_exp = int(ac_sec.get('premiumExpiryTime', st_sec.get('premiumExpiryTime', 0)) or 0)
			base_exp = max(now_ts, cur_exp)
			new_expiry = base_exp + int(days) * 86400
			ac_sec['premiumExpiryTime'] = new_expiry
			st_sec['premiumExpiryTime'] = new_expiry
			cur_attrs = int(ac_sec.get('attrs', st_sec.get('attrs', 65534)) or 65534)
			new_attrs = cur_attrs | 1
			ac_sec['attrs'] = new_attrs
			st_sec['attrs'] = new_attrs
			from gui.mods.offhangar.state import update_account_premium_state
			update_account_premium_state(premium_expiry_time=new_expiry, gold=new_gold)
		except Exception:
			pass
		try:
			player = BigWorld.player()
			if player is not None and hasattr(player, 'stats') and player.stats is not None:
				cache = getattr(player.stats, '_Stats__cache', None)
				if isinstance(cache, dict):
					cache.setdefault('stats', {})['gold'] = new_gold
					cache.setdefault('stats', {})['attrs'] = new_attrs
					cache.setdefault('stats', {})['premiumExpiryTime'] = new_expiry
					cache.setdefault('account', {})['gold'] = new_gold
					cache.setdefault('account', {})['attrs'] = new_attrs
					cache.setdefault('account', {})['premiumExpiryTime'] = new_expiry
		except Exception:
			pass
		diff = {
			'stats': {'gold': new_gold, 'attrs': new_attrs, 'premiumExpiryTime': new_expiry},
			'account': {'gold': new_gold, 'attrs': new_attrs, 'premiumExpiryTime': new_expiry},
		}
		def _refresh_header_prem(_ng=new_gold, _na=new_attrs, _ne=new_expiry):
			try:
				from gui.ClientUpdateManager import g_clientUpdateManager
				g_clientUpdateManager.update({'stats': {'gold': _ng, 'attrs': _na, 'premiumExpiryTime': _ne}, 'account': {'attrs': _na, 'premiumExpiryTime': _ne}})
			except Exception:
				pass
			try:
				from gui.WindowsManager import g_windowsManager
				win = getattr(g_windowsManager, 'window', None)
				if win is not None:
					if hasattr(win, 'setGold'):
						win.setGold(_ng)
					if hasattr(win, 'setAccountsAttrs'):
						win.setAccountsAttrs(_na, premiumExpiryTime=_ne)
			except Exception:
				pass
		BigWorld.callback(0.05, _refresh_header_prem)
		return _success_with_update(diff)
	except Exception:
		LOG_CURRENT_EXCEPTION()
		return _success()


def handle_buy_slot(fake_server, requestID, cmd, args):
	"""CMD_BUY_SLOT (205): Buy a garage vehicle slot."""
	try:
		st_all = getOfflineStats()
		st_sec = st_all.get('stats', {})
		ac_sec = st_all.get('account', {})
		new_slots = int(ac_sec.get('slots', st_sec.get('slots', 2000)) or 2000) + 1
		ac_sec['slots'] = new_slots
		st_sec['slots'] = new_slots
		try:
			from gui.mods.offhangar.state import update_account_premium_state
			update_account_premium_state(slots=new_slots)
		except Exception:
			pass
		return _success_with_update({'stats': {'slots': new_slots}, 'account': {'slots': new_slots}})
	except Exception:
		return _success()


def handle_buy_berths(fake_server, requestID, cmd, args):
	"""CMD_BUY_BERTHS (206): Buy barracks berths."""
	try:
		st_all = getOfflineStats()
		st_sec = st_all.get('stats', {})
		ac_sec = st_all.get('account', {})
		new_berths = int(ac_sec.get('berths', st_sec.get('berths', 40)) or 40) + 16
		ac_sec['berths'] = new_berths
		st_sec['berths'] = new_berths
		return _success_with_update({'stats': {'berths': new_berths}, 'account': {'berths': new_berths}})
	except Exception:
		return _success()


def handle_exchange_gold(fake_server, requestID, cmd, args):
	"""CMD_EXCHANGE (202): Exchange gold to credits."""
	try:
		arr = args[0] if len(args) == 1 and isinstance(args[0], (list, tuple)) else args
		gold_amt = 0
		for _v in (arr or ()):
			try:
				_iv = int(round(float(_v)))
				if 0 < _iv <= 1000000:
					gold_amt = _iv
			except Exception:
				pass
		if career.is_active():
			# checked against the real balance and saved (the code below does neither)
			paid = _career_money(gold_amt * 400, -gold_amt) if gold_amt else None
			if paid is None:
				return _unavailable('NOT_ENOUGH_GOLD')
			return _success_with_update(dict(paid, account=dict(paid['stats'])))
		st_all = getOfflineStats()
		st_sec = st_all.get('stats', {})
		ac_sec = st_all.get('account', {})
		new_gold = max(0, int(st_sec.get('gold', 1000000) or 1000000) - gold_amt)
		new_creds = int(st_sec.get('credits', 100000000) or 100000000) + gold_amt * 400
		st_sec['gold'] = ac_sec['gold'] = new_gold
		st_sec['credits'] = ac_sec['credits'] = new_creds
		return _success_with_update({'stats': {'gold': new_gold, 'credits': new_creds}, 'account': {'gold': new_gold, 'credits': new_creds}})
	except Exception:
		return _success()

def handle_unavailable(fake_server, requestID, cmd, args):
	"""Refuse a purchase/money command honestly instead of reporting success.

	`handle_prebattle` used to answer these with a bare `_success()`, because the
	numeric fallbacks for two names 0.8.2 does not have (`CMD_PREBATTLE_ACTION`,
	`CMD_ARENA_LIST`) landed on real command ids: `AccountCommands.py:40-44` has
	`CMD_EXCHANGE=202`, `CMD_FREE_XP_CONV=203`, `CMD_PREMIUM=204`, `CMD_BUY_SLOT=205`,
	`CMD_BUY_BERTHS=206`. Measured 06.10 12:32 - clicking 'buy premium' produced
	`doCmdInt3 204 ... 0 360.0 0` -> `Router.dispatch 227 204 handler:
	handle_prebattle` -> `onCmdResponse ... 0` (false success) -> the dialog took its
	success branch with no data behind it and the client died with
	`0xC0000005 @ 0x00C66B43 (Read @ 0x0)`. A negative result makes the Flash dialog
	show an error and stay alive. `handle_unknown` is deliberately left alone: our own
	flows may depend on its permissive answer.
	"""
	LOG_DEBUG('CommandRouter.unavailable', requestID, cmd, args)
	return _unavailable()


def _success(data=None):
	return RequestResult(AccountCommands.RES_SUCCESS, '', data)


def _success_with_update(diff, data=None):
	if diff:
		try:
			import BigWorld
			player = BigWorld.player()
			if player is not None:
				inv = getattr(player, 'inventory', None)
				if inv is not None and hasattr(inv, 'synchronize'):
					try:
						inv.synchronize(False, diff)
					except Exception:
						pass
				try:
					if hasattr(player, '_update'):
						_rev0 = 0
						if hasattr(player, 'syncData') and hasattr(player.syncData, 'revision'):
							_rev0 = int(getattr(player.syncData, 'revision', 0) or 0)
						diff['prevRev'] = _rev0
						diff['rev'] = _rev0 + 1
						player._update(True, diff)
				except Exception:
					pass
				def _deferred_fitting_update(_p=player, _d=diff):
					try:
						_refresh_current_vehicle()
					except Exception:
						LOG_CURRENT_EXCEPTION()
				BigWorld.callback(0.08, _deferred_fitting_update)
		except Exception:
			LOG_CURRENT_EXCEPTION()
	return _success(data=data)


def _stream():
	return RequestResult(AccountCommands.RES_STREAM, '', None)


def _get_inventory_cache():
	player = BigWorld.player()
	inv = getattr(player, 'inventory', None)
	if inv is None:
		return None
	cache = getattr(inv, '_Inventory__cache', None)
	if not isinstance(cache, dict):
		return None
	return cache


def _get_inventory_data():
	"""Return the live inventory data dict (keyed by itemTypeIdx 1..11)."""
	player = BigWorld.player()
	cache = _get_inventory_cache()
	if cache is not None:
		data = cache.get('inventory')
		if isinstance(data, dict):
			return data
		if ITEM_TYPE_INDICES['vehicle'] in cache:
			if player is not None:
				player._offhangar_inventory = cache
			return cache
	if player is not None:
		syncData = getattr(player, 'syncData', None)
		if isinstance(syncData, dict):
			data = syncData.get('inventory')
			if isinstance(data, dict):
				return data
		data = getattr(player, '_offhangar_inventory', None)
		if isinstance(data, dict):
			return data
	return None


def _get_item_type_idx(compactDescr):
	try:
		return items.getTypeOfCompactDescr(compactDescr)
	except Exception:
		LOG_CURRENT_EXCEPTION()
	return None


def _add_inventory_item(compactDescr, count):
	invData = _get_inventory_data()
	itemTypeIdx = _get_item_type_idx(compactDescr)
	if invData is None or itemTypeIdx is None:
		LOG_DEBUG('Fitting.buyItem.noInventory', compactDescr, count)
		return None
	bucket = invData.setdefault(itemTypeIdx, {})
	if not isinstance(bucket, dict):
		return None
	bucket[compactDescr] = bucket.get(compactDescr, 0) + max(1, int(count or 1))
	save_item_state(invData, itemTypeIdx)
	return (itemTypeIdx, bucket[compactDescr])


def _inventory_add_diff(compactDescr, count):
	"""Buy an item AND return the inventory diff to push to the client, so
	the Research/buy panel sees it as owned (without this the module is
	installed on the vehicle but still shows as buyable -> re-buy loop)."""
	res = _add_inventory_item(compactDescr, count)
	if not res:
		return None
	itemTypeIdx, newCount = res
	return {'inventory': {itemTypeIdx: {compactDescr: newCount}}}


def _merge_diff(a, b):
	if not a:
		return b
	if not b:
		return a
	from gui.mods.offhangar.utils import deepUpdate
	return deepUpdate(a, b)


def _get_vehicle_data():
	invData = _get_inventory_data()
	if invData is None:
		return None
	return invData.get(ITEM_TYPE_INDICES['vehicle'], {})


def _persist_vehicle(vehInvID):
	invData = _get_inventory_data()
	if invData is not None:
		save_vehicle_state(invData, vehInvID)


def _set_vehicle_ammo_for_current_gun(vehData, vehInvID, vehDescr):
	try:
		turretGun = (
			vehicles.makeIntCompactDescrByID('vehicleTurret', *vehDescr.turret['id']),
			vehicles.makeIntCompactDescrByID('vehicleGun', *vehDescr.gun['id'])
		)
		ammo = vehicles.getDefaultAmmoForGun(vehDescr.gun)
		vehData.setdefault('shells', {})[vehInvID] = ammo
		vehData.setdefault('shellsLayout', {})[vehInvID] = {turretGun: ammo}
	except Exception:
		LOG_CURRENT_EXCEPTION()


def _refresh_current_vehicle():
	try:
		from CurrentVehicle import g_currentVehicle
		# onChanged() triggers synchronous Hangar.__onCurrentVehicleChanged.
		# Do NOT call update() here: update() runs an asynchronous 4-yield requester
		# that puts up Waiting.show('updateCurrentVehicle') and freezes the UI on module fitting.
		for methodName in ('onChanged', 'refreshModel', 'refresh'):
			method = getattr(g_currentVehicle, methodName, None)
			if callable(method):
				try:
					method()
					return
				except TypeError:
					continue
	except Exception:
		LOG_CURRENT_EXCEPTION()


def _legacy_handle_equip_module_unused(fake_server, requestID, cmd, args):
	if len(args) >= 2:
		vehInvID = args[0]
		moduleCD = args[1]
		if moduleCD:
			diff = _install_vehicle_module(vehInvID, moduleCD)
			if not diff:
				return _unavailable('MODULE_EQUIP_FAILED')
			return _success_with_update(diff)
	return _unavailable('INVALID_MODULE_EQUIP')


def handle_equip_opt_device(fake_server, requestID, cmd, args):
	if len(args) >= 3:
		vehInvID = args[0]
		deviceCD = args[1]
		slotIdx = args[2]
		diff = _equip_optional_device(vehInvID, deviceCD, slotIdx)
		return _success_with_update(diff)
	return _success()


# Which VehicleDescr attribute holds the fitted component of each module type.
# Needed to hand the REMOVED module back to the depot on a swap.
_MODULE_ATTR_BY_TYPE = {
	'vehicleChassis': 'chassis',
	'vehicleEngine': 'engine',
	'vehicleFuelTank': 'fuelTank',
	'vehicleRadio': 'radio',
	'vehicleTurret': 'turret',
	'vehicleGun': 'gun',
}


def _fitted_modules(vehDescr):
	"""{itemTypeIdx: compactDescr} of the modules fitted on a vehicle descriptor."""
	fitted = {}
	for typeName, attr in _MODULE_ATTR_BY_TYPE.items():
		typeIdx = ITEM_TYPE_INDICES.get(typeName)
		cd = (getattr(vehDescr, attr, None) or {}).get('compactDescr')
		if typeIdx is not None and cd:
			fitted[typeIdx] = cd
	return fitted


def _fitting_change_diff(before, after, depot_count, give_back):
	"""Inventory diff for a fitting change (before/after from _fitted_modules).

	Every module that came off goes back to the depot, and every module that went on
	is named with its depot count. The Research page takes getInvItem(cd).pack() for
	each node whose 'installed' mark flips (techtree/data.py invalidateInstalled); a
	module it was never told about is None there, the update dies and no check mark
	is drawn. One install can change two modules (a turret that takes a gun with it).
	"""
	diff = None
	for typeIdx, newCD in after.items():
		oldCD = before.get(typeIdx)
		if oldCD == newCD:
			continue
		if oldCD:
			diff = _merge_diff(diff, give_back(oldCD, 1))
		diff = _merge_diff(diff, {'inventory': {typeIdx: {newCD: depot_count(typeIdx, newCD)}}})
	return diff


def _install_vehicle_module(vehInvID, moduleCompactDescr, gunCompDescr=0):
	invData = _get_inventory_data()
	if invData is None:
		return None
	vehData = invData.get(ITEM_TYPE_INDICES['vehicle'], {})
	compDescrs = vehData.get('compDescr', {})
	oldCompDescr = compDescrs.get(vehInvID)
	if not oldCompDescr:
		return None
	itemTypeIdx = _get_item_type_idx(moduleCompactDescr)
	if itemTypeIdx not in _VEHICLE_MODULE_TYPES:
		return None
	try:
		vehDescr = vehicles.VehicleDescr(compactDescr=oldCompDescr)
		_before = _fitted_modules(vehDescr)
		# Only what the player asked for goes on: no suspension upgrade and no turret or
		# gun picked for them. Same checks as the client makes before it asks
		# (too heavy, gun does not fit the turret), so a refusal here is an honest one.
		if itemTypeIdx == ITEM_TYPE_INDICES.get('vehicleTurret'):
			# gunCompDescr 0 keeps the fitted gun; otherwise it is the gun the client
			# chose from the depot to go on with this turret.
			mayInstall = vehDescr.mayInstallTurret(moduleCompactDescr, gunCompDescr)
		else:
			mayInstall = vehDescr.mayInstallComponent(moduleCompactDescr)
		if not mayInstall[0]:
			LOG_DEBUG('Fitting.install.refused', vehInvID, moduleCompactDescr, mayInstall[1])
			return None
		if itemTypeIdx == ITEM_TYPE_INDICES.get('vehicleTurret'):
			vehDescr.installTurret(moduleCompactDescr, gunCompDescr)
		else:
			vehDescr.installComponent(moduleCompactDescr)
		compDescrs[vehInvID] = vehDescr.makeCompactDescr()
		if itemTypeIdx in (
			ITEM_TYPE_INDICES.get('vehicleTurret'),
			ITEM_TYPE_INDICES.get('vehicleGun')
		):
			_set_vehicle_ammo_for_current_gun(vehData, vehInvID, vehDescr)
		_persist_vehicle(vehInvID)
		LOG_DEBUG('Fitting.install.ok', vehInvID, moduleCompactDescr, 'typeIdx', itemTypeIdx)
		_back = None
		try:
			_back = _fitting_change_diff(
				_before, _fitted_modules(vehDescr),
				lambda typeIdx, cd: (invData.get(typeIdx) or {}).get(cd),
				_inventory_add_diff)
		except Exception:
			LOG_CURRENT_EXCEPTION()
		
		diff = {
			'inventory': {
				ITEM_TYPE_INDICES['vehicle']: {
					'compDescr': {vehInvID: compDescrs[vehInvID]},
					'shellsLayout': {vehInvID: vehData.get('shellsLayout', {}).get(vehInvID)},
					'shells': {vehInvID: vehData.get('shells', {}).get(vehInvID)}
				}
			}
		}
		return _merge_diff(_back, diff)
	except Exception:
		LOG_CURRENT_EXCEPTION()
	return None


def _equip_optional_device(vehInvID, deviceCompactDescr, slotIdx):
	vehData = _get_vehicle_data()
	if vehData is None:
		return None
	compDescrs = vehData.get('compDescr', {})
	oldCompDescr = compDescrs.get(vehInvID)
	if not oldCompDescr:
		return None
	try:
		vehDescr = vehicles.VehicleDescr(compactDescr=oldCompDescr)
		if deviceCompactDescr:
			vehDescr.installOptionalDevice(deviceCompactDescr, slotIdx)
		else:
			vehDescr.removeOptionalDevice(slotIdx)
		compDescrs[vehInvID] = vehDescr.makeCompactDescr()
		_persist_vehicle(vehInvID)
		LOG_DEBUG('Fitting.optDevice.ok', vehInvID, deviceCompactDescr, slotIdx)

		diff = {
			'inventory': {
				ITEM_TYPE_INDICES['vehicle']: {
					'compDescr': {vehInvID: compDescrs[vehInvID]},
					'eqs': {vehInvID: vehData.get('eqs', {}).get(vehInvID)}
				}
			}
		}
		return diff
	except Exception:
		LOG_CURRENT_EXCEPTION()
	return None


def _pair_layout(values):
	result = []
	idx = 0
	while idx + 1 < len(values):
		result.append((values[idx], values[idx + 1]))
		idx += 2
	return result


def _current_turret_gun_key(vehInvID):
	vehData = _get_vehicle_data()
	if vehData is None:
		return None
	compDescr = vehData.get('compDescr', {}).get(vehInvID)
	if not compDescr:
		return None
	try:
		vehDescr = vehicles.VehicleDescr(compactDescr=compDescr)
		return (
			vehicles.makeIntCompactDescrByID('vehicleTurret', *vehDescr.turret['id']),
			vehicles.makeIntCompactDescrByID('vehicleGun', *vehDescr.gun['id'])
		)
	except Exception:
		LOG_CURRENT_EXCEPTION()
	return None


def _set_shells(vehInvID, values):
	vehData = _get_vehicle_data()
	if vehData is None:
		return None
	if len(values) % 2:
		LOG_DEBUG('Fitting.shells.invalid_pair_count', vehInvID, len(values))
		return None
	paid = None
	if values:
		shellsLayout = list(values)
		shells = []
		for i in xrange(0, len(values), 2):
			shells.append(abs(values[i]))
			shells.append(values[i + 1])
		paid = _career_pay_for_load(vehData, vehInvID, shells=shells)
		if paid is False:
			return None
		turretGun = _current_turret_gun_key(vehInvID)
		if turretGun is not None:
			vehData.setdefault('shellsLayout', {})[vehInvID] = {turretGun: shellsLayout}
		vehData.setdefault('shells', {})[vehInvID] = shells
	_persist_vehicle(vehInvID)
	LOG_DEBUG('Fitting.shells.ok', vehInvID, values)
	diff = {
		'inventory': {
			ITEM_TYPE_INDICES['vehicle']: {
				'shellsLayout': {vehInvID: vehData.get('shellsLayout', {}).get(vehInvID)},
				'shells': {vehInvID: vehData.get('shells', {}).get(vehInvID)}
			}
		}
	}
	return _merge_diff(diff, paid)


def _set_equipments(vehInvID, values):
	vehData = _get_vehicle_data()
	if vehData is None:
		return False
	_norm_eqs = [abs(int(x or 0)) for x in (values or [])[:3]]
	while len(_norm_eqs) < 3:
		_norm_eqs.append(0)
	paid = _career_pay_for_load(vehData, vehInvID, eqs=_norm_eqs)
	if paid is False:
		return None
	vehData.setdefault('eqs', {})[vehInvID] = list(_norm_eqs)
	vehData.setdefault('eqsLayout', {})[vehInvID] = list(_norm_eqs)
	_persist_vehicle(vehInvID)
	LOG_DEBUG('Fitting.eqs.ok', vehInvID, _norm_eqs)
	diff = {
		'inventory': {
			ITEM_TYPE_INDICES['vehicle']: {
				'eqs': {vehInvID: vehData.get('eqs', {}).get(vehInvID)},
				'eqsLayout': {vehInvID: vehData.get('eqsLayout', {}).get(vehInvID)}
			}
		}
	}
	return _merge_diff(diff, paid)


def _set_layouts(arr):
	LOG_DEBUG('Fitting.set_layouts.arr', arr)
	# The array from doCmdIntArr for CMD_SET_AND_FILL_LAYOUTS (108) in stock 0.8.2 is:
	# [shopRev, vehInvID, shellsLen, shell0_cd, shell0_cnt, ..., eqsLen, eq0_cd, ...]
	if len(arr) < 2:
		return None
	vehData = _get_vehicle_data()
	if vehData is None:
		return None
	compDescrs = vehData.get('compDescr', {})
	if len(arr) >= 2 and arr[1] in compDescrs:
		vehInvID = arr[1]
		pos = 2
	elif arr[0] in compDescrs:
		vehInvID = arr[0]
		pos = 1
	elif arr[0] == 0 and len(arr) >= 2:
		vehInvID = arr[1]
		pos = 2
	elif len(arr) >= 2:
		vehInvID = arr[1]
		pos = 2
	else:
		vehInvID = arr[0]
		pos = 1

	shellsLen = arr[pos] if pos < len(arr) else 0
	pos += 1
	shellValues = list(arr[pos:pos + shellsLen])
	pos += shellsLen
	eqsLen = arr[pos] if pos < len(arr) else 0
	pos += 1
	eqsValues = list(arr[pos:pos + eqsLen])
	if len(shellValues) % 2:
		LOG_DEBUG('Fitting.layouts.invalid_shell_pair_count', vehInvID, len(shellValues))
		return None
	shells = None
	if shellValues:
		shellsLayout = list(shellValues)
		shells = []
		for i in xrange(0, len(shellValues), 2):
			shells.append(abs(shellValues[i]))
			shells.append(shellValues[i + 1])
	eqsList = None
	if eqsValues is not None:
		if len(eqsValues) == 6 or (len(eqsValues) % 2 == 0 and len(eqsValues) > 3):
			eqsList = [abs(int(eqsValues[i] or 0)) for i in xrange(0, min(len(eqsValues), 6), 2)]
		else:
			eqsList = [abs(int(x or 0)) for x in eqsValues[:3]]
		while len(eqsList) < 3:
			eqsList.append(0)
	# nothing is stored before the career has paid for the whole new load
	paid = _career_pay_for_load(vehData, vehInvID, shells=shells, eqs=eqsList)
	if paid is False:
		return None
	if shells is not None:
		turretGun = _current_turret_gun_key(vehInvID)
		if turretGun is not None:
			vehData.setdefault('shellsLayout', {})[vehInvID] = {turretGun: shellsLayout}
		vehData.setdefault('shells', {})[vehInvID] = shells
	if eqsList is not None:
		vehData.setdefault('eqsLayout', {})[vehInvID] = list(eqsList)
		vehData.setdefault('eqs', {})[vehInvID] = list(eqsList)
	_persist_vehicle(vehInvID)
	LOG_DEBUG('Fitting.layouts.ok', vehInvID, shellValues, eqsValues)
	diff = {
		'inventory': {
			ITEM_TYPE_INDICES['vehicle']: {
				'shellsLayout': {vehInvID: vehData.get('shellsLayout', {}).get(vehInvID)},
				'eqsLayout': {vehInvID: vehData.get('eqsLayout', {}).get(vehInvID)},
				'eqs': {vehInvID: vehData.get('eqs', {}).get(vehInvID)},
				'shells': {vehInvID: vehData.get('shells', {}).get(vehInvID)}
			}
		}
	}
	return _merge_diff(diff, paid)


def _change_vehicle_setting(vehInvID, setting, isOn):
	vehData = _get_vehicle_data()
	if vehData is None:
		return False
	settings = vehData.setdefault('settings', {})
	value = settings.get(vehInvID, 0)
	if isOn:
		value |= setting
	else:
		value &= ~setting
	settings[vehInvID] = value
	_persist_vehicle(vehInvID)
	LOG_DEBUG('Fitting.settings.ok', vehInvID, setting, isOn)
	return True


def handle_server_stats(fake_server, requestID, cmd, args):
	player = BigWorld.player()
	tnow = time.time()
	key = (requestID, cmd)
	lastKey = getattr(player, '_offhangar_stats_last_key', None)
	lastT = getattr(player, '_offhangar_stats_last_time', 0.0)
	dedupe = (
		getattr(player, 'isOffline', False)
		and key == lastKey
		and (tnow - lastT) < 0.3
	)
	if dedupe:
		LOG_DEBUG('Offline.stats dedupe skip receiveServerStats', requestID, cmd)
	else:
		try:
			BigWorld.player().receiveServerStats({
				'clusterCCU': 155000 * (1 - random.uniform(0.0, 0.15)),
				'regionCCU': 815000 * (1 - random.uniform(0.0, 0.15))
			})
		except Exception:
			LOG_CURRENT_EXCEPTION()
	player._offhangar_stats_last_key = key
	player._offhangar_stats_last_time = tnow

	# Removed heuristic501Burst to prevent auto-start
	return _success()


def handle_complete_tutorial(fake_server, requestID, cmd, args):
	if len(args) >= 2 and _install_vehicle_module(args[0], args[1]):
		return _success()
	return _success({})


def _purchase_item_label(compactDescr):
	try:
		itemTypeIdx = _get_item_type_idx(compactDescr)
		for name in ('shell', 'equipment', 'optionalDevice', 'vehicleChassis',
			'vehicleEngine', 'vehicleFuelTank', 'vehicleRadio',
			'vehicleTurret', 'vehicleGun'):
			if name in ITEM_TYPE_INDICES and itemTypeIdx == ITEM_TYPE_INDICES[name]:
				return name
		return 'typeIdx=%s' % itemTypeIdx
	except Exception:
		return 'unknown'


def handle_buy_item(fake_server, requestID, cmd, args):
	compactDescr = args[1] if len(args) > 1 else 0
	count = args[2] if len(args) > 2 else 1
	label = _purchase_item_label(compactDescr) if compactDescr else 'missing'
	LOG_DEBUG('PURCHASE.item.begin req=%s cmd=%s kind=%s count=%s' % (
		requestID, cmd, label, count))
	diff = None
	if compactDescr:
		paid = _career_pay_for_item(compactDescr, count, len(args) > 3 and args[3])
		if paid is False:
			return _unavailable('BUY_ITEM_REFUSED')
		diff = _merge_diff(_inventory_add_diff(compactDescr, count), paid)
		if diff:
			LOG_DEBUG('Shop.buyItem.ok', compactDescr, count)
		else:
			LOG_DEBUG('Shop.buyItem.skip', compactDescr, count)
	LOG_DEBUG('PURCHASE.item.dispatch_done req=%s kind=%s updated=%s' % (
		requestID, label, bool(diff)))
	if diff:
		return _success_with_update(diff)
	return _success()


def handle_buy_and_equip_item(fake_server, requestID, cmd, args):
	arr = args[0] if len(args) == 1 and isinstance(args[0], (list, tuple)) else args
	vehData = _get_vehicle_data()
	compDescrs = (vehData.get('compDescr', {}) if vehData else {})
	if len(arr) >= 3 and arr[2] in compDescrs:
		# Stock 0.8.2 format: [cacheRev, compDescr, vehInvID, slotIdx, isPaidRemoval, gunCompDescr]
		compactDescr = arr[1]
		vehInvID = arr[2]
		slotIdx = arr[3] if len(arr) > 3 else 0
	elif len(arr) >= 2 and arr[0] in compDescrs:
		vehInvID = arr[0]
		compactDescr = arr[1]
		slotIdx = arr[2] if len(arr) > 2 else 0
	elif len(arr) >= 3:
		compactDescr = arr[1]
		vehInvID = arr[2]
		slotIdx = arr[3] if len(arr) > 3 else 0
	elif len(arr) >= 2:
		vehInvID = arr[0]
		compactDescr = arr[1]
		slotIdx = 0
	else:
		LOG_DEBUG('PURCHASE.buy_equip.invalid req=%s cmd=%s argc=%s' % (
			requestID, cmd, len(arr)))
		return _success()

	label = _purchase_item_label(compactDescr) if compactDescr else 'missing'
	LOG_DEBUG('PURCHASE.buy_equip.begin req=%s cmd=%s kind=%s vehicle=%s' % (
		requestID, cmd, label, vehInvID))
	diff = None
	if compactDescr:
		paid = _career_pay_for_item(compactDescr, 1)
		if paid is False:
			return _unavailable('BUY_ITEM_REFUSED')
		# Buy (adds to inventory + its diff) AND equip, then merge both diffs
		# so the client learns the item is BOTH owned and installed.
		inv_diff = _merge_diff(_inventory_add_diff(compactDescr, 1), paid)
		itemTypeIdx = _get_item_type_idx(compactDescr)
		if itemTypeIdx == ITEM_TYPE_INDICES.get('optionalDevice'):
			equip_diff = _equip_optional_device(vehInvID, compactDescr, slotIdx)
		elif itemTypeIdx == ITEM_TYPE_INDICES.get('equipment'):
			eqs = list(vehData.get('eqs', {}).get(vehInvID, [0, 0, 0])) if vehData else [0, 0, 0]
			while len(eqs) < 3:
				eqs.append(0)
			if 0 <= slotIdx < 3:
				eqs[slotIdx] = compactDescr
			equip_diff = _set_equipments(vehInvID, eqs)
		else:
			# stock format carries the gun for a turret swap as the 6th value
			equip_diff = _install_vehicle_module(vehInvID, compactDescr, arr[5] if len(arr) > 5 else 0)
		diff = _merge_diff(inv_diff, equip_diff)
	LOG_DEBUG('PURCHASE.buy_equip.dispatch_done req=%s kind=%s updated=%s' % (
		requestID, label, bool(diff)))

	if diff:
		return _success_with_update(diff)
	return _success()


def handle_equip_module(fake_server, requestID, cmd, args):
	"""CMD_EQUIP (101): install a vehicle module already owned in inventory.
	Args: (vehInvID, moduleCompactDescr, gunCompactDescr) - the third is 0 except
	for a turret that takes another gun with it (Inventory.equipTurret).
	"""
	if len(args) >= 2:
		vehInvID = args[0]
		moduleCD = args[1]
		if moduleCD:
			diff = _install_vehicle_module(vehInvID, moduleCD, args[2] if len(args) > 2 else 0)
			if not diff:
				return _unavailable('MODULE_EQUIP_FAILED')
			return _success_with_update(diff)
	return _unavailable('INVALID_MODULE_EQUIP')


def handle_equip_optional_device(fake_server, requestID, cmd, args):
	if len(args) >= 3:
		diff = _equip_optional_device(args[0], args[1], args[2])
		return _success_with_update(diff)
	return _success()


def handle_equip_shells(fake_server, requestID, cmd, args):
	arr = args[0] if len(args) == 1 and isinstance(args[0], (list, tuple)) else args
	LOG_DEBUG('PURCHASE.shells_equip.begin req=%s cmd=%s argc=%s' % (
		requestID, cmd, len(arr)))
	if len(arr) >= 2:
		diff = _set_shells(arr[0], list(arr[1:]))
		LOG_DEBUG('PURCHASE.shells_equip.dispatch_done req=%s updated=%s' % (
			requestID, bool(diff)))
		if diff is None:
			return _unavailable('INVALID_SHELL_LAYOUT')
		return _success_with_update(diff)
	LOG_DEBUG('PURCHASE.shells_equip.invalid req=%s argc=%s' % (requestID, len(arr)))
	return _success()


def handle_equip_equipments(fake_server, requestID, cmd, args):
	arr = args[0] if len(args) == 1 and isinstance(args[0], (list, tuple)) else args
	LOG_DEBUG('PURCHASE.consumables_equip.begin req=%s cmd=%s argc=%s' % (
		requestID, cmd, len(arr)))
	if len(arr) >= 2:
		diff = _set_equipments(arr[0], list(arr[1:]))
		LOG_DEBUG('PURCHASE.consumables_equip.dispatch_done req=%s updated=%s' % (
			requestID, bool(diff)))
		if diff is None and career.is_active():
			return _unavailable('NOT_ENOUGH_CREDITS')
		return _success_with_update(diff)
	LOG_DEBUG('PURCHASE.consumables_equip.invalid req=%s argc=%s' % (requestID, len(arr)))
	return _success()


def handle_set_and_fill_layouts(fake_server, requestID, cmd, args):
	arr = args[0] if len(args) == 1 and isinstance(args[0], (list, tuple)) else args
	diff = _set_layouts(list(arr))
	if diff is None or diff is False:
		return _unavailable('INVALID_FITTING_LAYOUT')
	return _success_with_update(diff, data={'shells': [], 'eqs': []})


def handle_vehicle_settings(fake_server, requestID, cmd, args):
	if len(args) >= 3:
		_change_vehicle_setting(args[0], args[1], args[2])
	return _success()


def handle_sync_data(fake_server, requestID, cmd, args):
	revision = args[0] if args else 0
	data = {'rev': revision + 2, 'prevRev': revision}
	data.update(getOfflineInventory())
	data.update(getOfflineStats())
	data.update(getOfflineQuestsProgress())
	normalize_offline_stats(data.get('stats', {}))
	# Cache the inventory so _get_inventory_data() can find it before the
	# Inventory object's internal cache is populated (0.8.2 offline path).
	try:
		player = BigWorld.player()
		if getattr(player, 'isOffline', False):
			player._offhangar_inventory = data.get('inventory')
			LOG_DEBUG('Fitting.inventoryCached', len(player._offhangar_inventory) if player._offhangar_inventory else 0)
	except Exception:
		pass
	# Force AccountSyncData to report as synchronized so Stats.get doesn't block.
	# This ensures eliteVehicles, slots etc. are available immediately in Hangar.
	try:
		player = BigWorld.player()
		if player is not None and hasattr(player, 'syncData'):
			syncData = player.syncData
			if not syncData._AccountSyncData__isSynchronized:
				syncData._AccountSyncData__isSynchronized = True
				# Fire all waiting subscribers with RES_CACHE result
				from AccountCommands import RES_CACHE
				subscribers = syncData._AccountSyncData__subscribers
				syncData._AccountSyncData__subscribers = []
				for cb in subscribers:
					try:
						cb(RES_CACHE)
					except Exception:
						pass
				LOG_DEBUG('Fitting.syncDataForced')
	except Exception:
		pass
	return _success(data)


from items import vehicles
import nations
nations_count = len(nations.NAMES)

def _get_customization_data():
	res = []
	try:
		for nationID in range(nations_count):
			cust = vehicles.g_cache.customization(nationID)
			res.append({
				'camouflages': dict((k, v.get('priceFactor', 1.0)) for k, v in cust.get('camouflages', {}).iteritems()),
				'inscriptions': {},
				'emblems': {},
				'horns': {}
			})
	except Exception:
		res = [{'camouflages': {}, 'inscriptions': {}, 'emblems': {}, 'horns': {}} for _ in range(nations_count)]
	return res

_customization_data = _get_customization_data()


def handle_sync_shop(fake_server, requestID, cmd, args):
	revision = args[0] if args else 0
	# Build minimal shop data the client needs.
	# slotsPrices: list of (goldCost, creditsCost) per slot purchase.
	# The Hangar reads price[1][0] where price = slotsPrices result, so it must be subscriptable.
	import nations
	nations_count = max(nations.INDICES.values()) + 2
	shop_data = {
		'rev': revision + 2,
		'prevRev': revision,
		'slotsPrices': [(3, 0), (3, 0), (3, 0), (3, 0), (3, 0)],
		'berthsPrices': [(3, 0), (3, 0)],
		'dailyXPFactor': 2,
		'exchangeRate': 400,
		'freeXPConversion': (25, 1),
		'freeXPToTManXPRate': 25,
		'goldPackets': [],
		'passportChangeCost': (0, 750000),
		'paidRemovalCost': (0, 10),
		'sellPriceModif': 0.5,
		'dropSkillsCost': [(0, 0), (0, 10000), (0, 20000), (1, 0)],
		'tankmanCost': [(0, 0), (0, 200000), (0, 400000), (50, 0)],
		'premiumCost': {1: 250, 3: 650, 7: 1250, 30: 2500, 180: 13500, 360: 24000},
		'isEnabledBuyingGoldShellsForCredits': True,
		'isEnabledBuyingGoldEqsForCredits': True,
		'tradeFees': {'selling': 0.5},
		'playerEmblemCost': {7: (50000, False), 30: (100000, False), 0: (100, True)},
		'playerInscriptionCost': {7: (50000, False), 30: (100000, False), 0: (100, True)},
		'hornCost': (50000, 100),
		'camouflageCost': {7: (50000, False), 30: (100000, False), 0: (100, True)},
		'customization': _customization_data,
		'playerEmblems': {'groups': {}},
		'items': getOfflineShopItems(),
		'ebank/vcoinExchangeRate': 0,
		'ebank/vcoinMaxTransactionValue': 0,
		'ebank/vcoinMinTransactionValue': 0,
	}
	BigWorld.callback(REQUEST_CALLBACK_TIME, _pack_stream(requestID, shop_data))
	return _stream()


def handle_sync_dossiers(fake_server, requestID, cmd, args):
	revision = args[0] if args else 0
	BigWorld.callback(REQUEST_CALLBACK_TIME, _pack_stream(requestID, (revision + 2, [])))
	return _stream()


def handle_set_language(fake_server, requestID, cmd, args):
	language = args[0] if args else 'ru'
	BigWorld.callback(REQUEST_CALLBACK_TIME, _pack_stream(requestID, language))
	return _stream()


def handle_enqueue_random(fake_server, requestID, cmd, args):
	cmdName = _ACCOUNT_CMD_INDEX.get(cmd, 'UNKNOWN_ENQUEUE')
	LOG_DEBUG('BattleStub.enqueue IGNORED', requestID, cmdName, cmd, args)
	schedule_random_battle_flow_after_enqueue(cmd, cmdName, args)
	return _success()


def handle_queue_info(fake_server, requestID, cmd, args):
	LOG_DEBUG('BattleStub.queueInfo', requestID, cmd, args)
	try:
		import BigWorld
		p = BigWorld.player()
		qinfo = None
		try:
			from gui.mods.offhangar.network_battle import queue_info_for_player
			qinfo = queue_info_for_player(p)
		except Exception:
			pass
		if qinfo is None:
			# Local mode retains the original synthetic queue population.
			qinfo = {
				'classes': [15, 42, 120, 5, 30],
				'levels': [0, 10, 20, 30, 40, 50, 60, 70, 150, 80, 100]
			}
		if p is not None and hasattr(p, 'receiveQueueInfo'):
			p.receiveQueueInfo(qinfo, {})
	except Exception:
		LOG_CURRENT_EXCEPTION()
	return _success()


def handle_stats_or_enqueue_collision(fake_server, requestID, cmd, args):
	"""
	AccountCommands index assigns 223/700 (ENQUEUE_RANDOM) but also 223 for SERVER_STATS
	in some builds. We distinguish by checking if args are mostly zeroes.
	"""
	int1 = args[0] if args else 0
	int2 = args[1] if len(args) > 1 else 0
	int3 = args[2] if len(args) > 2 else 0
	if int1 == 0 and int2 == 0 and int3 == 0:
		return handle_server_stats(fake_server, requestID, cmd, args)
	cmdName = _ACCOUNT_CMD_INDEX.get(cmd, 'UNKNOWN_ENQUEUE')
	LOG_DEBUG('BattleStub.enqueueSameIdAsStats IGNORED', requestID, cmdName, cmd, args)
	schedule_random_battle_flow_after_enqueue(cmd, cmdName, args)
	return _success()


def handle_prebattle(fake_server, requestID, cmd, args):
	LOG_DEBUG('BattleStub.prebattleOrQueue', requestID, cmd, args)
	return _success()


def handle_unknown(fake_server, requestID, cmd, args):
	# Fallback strategy for offline mode: do not break flow on unknown commands.
	LOG_DEBUG('CommandRouter.unknown', requestID, cmd, args)
	return _success()


def handle_tman_add_skill(fake_server, requestID, cmd, args):
	if len(args) >= 2:
		tmanInvID = args[0]
		skillName = args[1]
		diff = _tman_add_skill(tmanInvID, skillName)
		return _success_with_update(diff)
	return _success()

def _tman_add_skill(tmanInvID, skillName):
	invData = _get_inventory_data()
	if invData is None:
		return None
	tmanData = invData.get(ITEM_TYPE_INDICES['tankman'], {})
	compDescrs = tmanData.get('compDescr', {})
	try:
		tmanInvID = int(tmanInvID)
	except (ValueError, TypeError):
		pass
	if tmanInvID not in compDescrs:
		return None
	try:
		import items.tankmen
		if isinstance(skillName, (int, long)):
			skillName = items.tankmen.SKILL_NAMES[skillName]
		tDescr = items.tankmen.TankmanDescr(compactDescr=compDescrs[tmanInvID])
		if not career.is_active():
			# a career crew learns from the experience it has, nothing is given
			tDescr.addXP(10000000)
		tDescr.addSkill(skillName)
		compDescrs[tmanInvID] = tDescr.makeCompactDescr()
		save_item_state(invData, ITEM_TYPE_INDICES['tankman'])
		LOG_DEBUG('Fitting.tmanAddSkill.ok', tmanInvID, skillName)
		diff = {'inventory': {ITEM_TYPE_INDICES['tankman']: {'compDescr': {tmanInvID: compDescrs[tmanInvID]}}}}
		return diff
	except Exception:
		LOG_CURRENT_EXCEPTION()
	return None

def handle_tman_drop_skills(fake_server, requestID, cmd, args):
	if len(args) >= 1:
		tmanInvID = args[0]
		diff = _tman_drop_skills(tmanInvID)
		return _success_with_update(diff)
	return _success()

def _tman_drop_skills(tmanInvID):
	invData = _get_inventory_data()
	if invData is None:
		return None
	tmanData = invData.get(ITEM_TYPE_INDICES['tankman'], {})
	compDescrs = tmanData.get('compDescr', {})
	try:
		tmanInvID = int(tmanInvID)
	except (ValueError, TypeError):
		pass
	if tmanInvID not in compDescrs:
		return None
	try:
		import items.tankmen
		tDescr = items.tankmen.TankmanDescr(compactDescr=compDescrs[tmanInvID])
		if career.is_active():
			# a career crew keeps the experience its skills were worth, and gets no more
			tDescr.dropSkills(1.0)
		else:
			try:
				tDescr.dropSkills(0.0)
			except TypeError:
				tDescr.dropSkills()
			# Add back enough XP to let them re-select skills immediately
			tDescr.addXP(10000000)
		compDescrs[tmanInvID] = tDescr.makeCompactDescr()
		save_item_state(invData, ITEM_TYPE_INDICES['tankman'])
		LOG_DEBUG('Fitting.tmanDropSkills.ok', tmanInvID)
		diff = {'inventory': {ITEM_TYPE_INDICES['tankman']: {'compDescr': {tmanInvID: compDescrs[tmanInvID]}}}}
		return diff
	except Exception:
		LOG_CURRENT_EXCEPTION()
	return None

# --- career mode (core/career.py): research, tank trade, paid items ----------------
# On the default server these commands keep the answer they always had (handle_unknown).

_CAREER_GOLD_TO_CREDITS = 400  # exchangeRateForShellsAndEqs of the offline shop


def _career_price(compactDescr):
	"""(credits, gold) shop price of a tank type or an item; None if the shop has none."""
	try:
		itemTypeIdx, nationIdx, compID = vehicles.parseIntCompactDescr(compactDescr)
		prices = getOfflineShopItems().get(nationIdx, {}).get(itemTypeIdx, ({},))[0]
		price = prices.get(compID if itemTypeIdx == ITEM_TYPE_INDICES['vehicle'] else compactDescr)
		if price is not None:
			return int(price[0]), int(price[1])
	except Exception:
		LOG_CURRENT_EXCEPTION()
	return None


def _career_money(credits=0, gold=0):
	"""Add to (or with negative numbers take from) the career's credits and gold.
	Returns the stats diff with the new balances, or None if there is not enough."""
	from gui.mods.offhangar.state import get_account_premium_state, update_account_premium_state
	money = get_account_premium_state()
	credits, gold = money['credits'] + int(credits), money['gold'] + int(gold)
	if credits < 0 or gold < 0:
		return None
	update_account_premium_state(credits=credits, gold=gold)
	return {'stats': {'credits': credits, 'gold': gold}}


def _career_pay_for_item(compactDescr, count, goldForCredits=False):
	"""Charge the shop price in a career. Returns the stats diff to send, None on the
	default server (nothing to pay), False when the purchase is refused."""
	if not career.is_active():
		return None
	price = _career_price(compactDescr)
	if price is None:
		return False
	credits, gold = price
	if gold and goldForCredits:
		# gold shells and consumables bought at the credits rate
		credits, gold = credits + gold * _CAREER_GOLD_TO_CREDITS, 0
	if _get_item_type_idx(compactDescr) in _VEHICLE_MODULE_TYPES and compactDescr not in career.unlocks():
		return False
	count = max(1, int(count or 1))
	return _career_money(-credits * count, -gold * count) or False


def _career_change_supplies(changes):
	"""Shells and consumables going onto a tank (+n) or coming off it (-n), as
	{compactDescr: n}. What goes on is taken from the depot first and the rest is
	bought at the shop price (gold priced items at the credits rate); what comes off
	goes to the depot. Returns (diff for the client, credits spent), or None when the
	player cannot afford it - then nothing has changed."""
	invData = _get_inventory_data()
	if invData is None:
		return None
	plan = []
	cost = 0
	for compactDescr, delta in changes.items():
		if not compactDescr or not delta:
			continue
		itemTypeIdx = _get_item_type_idx(compactDescr)
		bucket = invData.setdefault(itemTypeIdx, {})
		have = int(bucket.get(compactDescr, 0) or 0)
		missing = max(0, delta - have)
		if missing:
			price = _career_price(compactDescr)
			if price is None:
				return None
			cost += (price[0] + price[1] * _CAREER_GOLD_TO_CREDITS) * missing
		plan.append((itemTypeIdx, bucket, compactDescr, max(0, have - delta)))
	paid = _career_money(-cost)
	if paid is None:
		return None
	depot = {}
	for itemTypeIdx, bucket, compactDescr, left in plan:
		if left:
			bucket[compactDescr] = left
		else:
			bucket.pop(compactDescr, None)
		depot.setdefault(itemTypeIdx, {})[compactDescr] = left or None
	for itemTypeIdx in depot:
		save_item_state(invData, itemTypeIdx)
	return _merge_diff({'inventory': depot} if depot else None, paid), cost


def _career_pay_for_load(vehData, vehInvID, shells=None, eqs=None):
	"""A career tank's new load is paid for before it is stored. `shells` is the flat
	[compactDescr, count, ...] list and `eqs` the three consumable slots about to be
	written (None = unchanged). Returns the diff to send along, None on the default
	server (nothing to pay), False when the player cannot afford the difference."""
	if not career.is_active():
		return None
	changes = {}
	def count(items, sign):
		for compactDescr, n in items:
			if compactDescr:
				changes[compactDescr] = changes.get(compactDescr, 0) + sign * int(n or 0)
	def pairs(flat):
		flat = flat or []
		return [(abs(flat[i]), flat[i + 1]) for i in xrange(0, len(flat) - 1, 2)]
	if shells is not None:
		count(pairs(shells), 1)
		count(pairs(vehData.get('shells', {}).get(vehInvID)), -1)
	if eqs is not None:
		count([(cd, 1) for cd in eqs], 1)
		count([(abs(int(cd or 0)), 1) for cd in (vehData.get('eqs', {}).get(vehInvID) or [])], -1)
	res = _career_change_supplies(changes)
	return False if res is None else res[0]


def career_settle_battle(vehCD, ammo_left, used_slots):
	"""Career, right after a battle: the shells fired and the consumables used are gone
	from the tank. They come back by themselves only where the player has switched on
	the tank's automatic resupply (the two check boxes of the Service window), and then
	they are paid for. ammo_left = [shell type, shells left, shell type, ...],
	used_slots = consumable slots (0..2) used up.
	Returns (credits for ammunition, credits for consumables, diff for the client)."""
	vehData = _get_vehicle_data()
	ids = _career_inv_ids([vehCD])
	if vehData is None or not ids:
		return 0, 0, None
	vehInvID = ids[0]
	flags = int(vehData.get('settings', {}).get(vehInvID, 0) or 0)
	shells = list(vehData.get('shells', {}).get(vehInvID) or [])
	ammoCost = 0
	diff = None
	leftByType = dict(zip(ammo_left[::2], ammo_left[1::2]))
	for pos in range(1, len(shells), 2):
		left = leftByType.get(abs(shells[pos - 1]))
		if left is None:
			continue
		left = max(0, int(left))
		fired = int(shells[pos] or 0) - left
		if fired <= 0:
			continue
		bought = None
		if flags & AccountCommands.VEHICLE_SETTINGS_FLAG.AUTO_LOAD:
			bought = _career_change_supplies({abs(shells[pos - 1]): fired})
		if bought is None:
			shells[pos] = left
		else:
			ammoCost += bought[1]
			diff = _merge_diff(diff, bought[0])
	eqs = list(vehData.get('eqs', {}).get(vehInvID) or [])
	equipCost = 0
	for slot in used_slots:
		if not 0 <= slot < len(eqs) or not eqs[slot]:
			continue
		bought = None
		if flags & AccountCommands.VEHICLE_SETTINGS_FLAG.AUTO_EQUIP:
			bought = _career_change_supplies({abs(int(eqs[slot])): 1})
		if bought is None:
			eqs[slot] = 0
		else:
			equipCost += bought[1]
			diff = _merge_diff(diff, bought[0])
	vehData.setdefault('shells', {})[vehInvID] = shells
	vehData.setdefault('eqs', {})[vehInvID] = eqs
	_persist_vehicle(vehInvID)
	return ammoCost, equipCost, _merge_diff(diff, {'inventory': {ITEM_TYPE_INDICES['vehicle']: {
		'shells': {vehInvID: shells}, 'eqs': {vehInvID: eqs}}}})


def _career_vehicle_diff(vehInvID, inventory):
	"""Inventory diff with everything `inventory` holds about one tank and its crew."""
	vehIdx, tmanIdx = ITEM_TYPE_INDICES['vehicle'], ITEM_TYPE_INDICES['tankman']
	vehData, tmanData = inventory.get(vehIdx, {}), inventory.get(tmanIdx, {})
	crew = [t for t in (vehData.get('crew', {}).get(vehInvID) or ()) if t is not None]
	return {'inventory': {
		vehIdx: dict((field, {vehInvID: values[vehInvID]})
			for field, values in vehData.items() if isinstance(values, dict) and vehInvID in values),
		tmanIdx: dict((field, dict((t, values[t]) for t in crew if t in values))
			for field, values in tmanData.items() if isinstance(values, dict)),
	}}


def _career_removed(diff):
	"""The same diff with every value None: the client drops those keys."""
	return {'inventory': dict(
		(typeIdx, dict((field, dict.fromkeys(values)) for field, values in fields.items()))
		for typeIdx, fields in diff['inventory'].items())}


def _career_inv_ids(vehCDs):
	"""Inventory ids of the garage tanks whose type is in vehCDs."""
	compDescrs = (_get_vehicle_data() or {}).get('compDescr', {})
	return [vehInvID for vehInvID, strCD in compDescrs.items()
		if vehicles.getVehicleType(strCD).compactDescr in vehCDs]


def career_tank_in_battle(vehInvID):
	"""True for a career tank that is still in the battle its player walked out of: it
	cannot start another one (offline_battle.begin_offline_battle_queue)."""
	return career.is_active() and vehInvID in _career_inv_ids(career.locks())


def career_lock(vehCD):
	"""Called by career.lock_vehicle while its player leaves the battle. The account keeps
	its inventory from before the battle, so the lock has to be put in there: the garage
	that loads next then shows the tank as 'in battle'."""
	inventory = getattr(BigWorld.player(), 'inventory', None)
	ids = _career_inv_ids([vehCD])
	if inventory is not None and ids:
		inventory.synchronize(False, {'cache': {'vehsLock': dict.fromkeys(ids, AccountCommands.LOCK_REASON.ON_ARENA)}})


def career_train_crew(vehCD, xp):
	"""Career: every crew member of the tank gets the battle's experience (the game's
	own TankmanDescr turns it into skill levels). Returns the inventory diff with the
	changed tankmen, or None when nobody was trained."""
	import items.tankmen
	invData = _get_inventory_data()
	ids = _career_inv_ids([vehCD])
	if invData is None or not ids or int(xp or 0) <= 0:
		return None
	tmanIdx = ITEM_TYPE_INDICES['tankman']
	compDescrs = invData.get(tmanIdx, {}).get('compDescr', {})
	changed = {}
	for tmanInvID in ((_get_vehicle_data() or {}).get('crew', {}).get(ids[0]) or ()):
		if tmanInvID in compDescrs:
			tDescr = items.tankmen.TankmanDescr(compactDescr=compDescrs[tmanInvID])
			tDescr.addXP(int(xp))
			compDescrs[tmanInvID] = changed[tmanInvID] = tDescr.makeCompactDescr()
	if not changed:
		return None
	save_item_state(invData, tmanIdx)
	return {'inventory': {tmanIdx: {'compDescr': changed}}}


def career_finish_battle(vehCD, earned):
	"""Called by career.release_due when the battle a player walked out of is over:
	book what he earned (kept back since he left), take the used supplies off the
	tank, drop its 'in battle' lock and tell the client all of it in one update.
	Returns (credits for ammunition, credits for consumables)."""
	from gui.mods.offhangar.state import get_account_premium_state
	ids = _career_inv_ids([vehCD])
	diff = {'cache': {'vehsLock': dict.fromkeys(ids)}}
	ammoCost = equipCost = 0
	if earned:
		career.book_battle(vehCD, earned['xp'], earned['free_xp'], earned['credits'], earned['repair'],
			gold=earned.get('gold', 0))  # a save from before 2.2.1 has none
		ammoCost, equipCost, supplies = career_settle_battle(vehCD, earned['ammo_left'], earned['used_slots'])
		diff = _merge_diff(diff, supplies)
		diff = _merge_diff(diff, career_train_crew(vehCD, earned['xp']))
		money = get_account_premium_state()
		diff = _merge_diff(diff, {'stats': {
			'credits': money['credits'], 'gold': money['gold'], 'freeXP': money['freeXP'],
			'vehTypeXP': {vehCD: career.veh_xp().get(vehCD, 0)}}})
	if ids:
		_success_with_update(diff)
	return ammoCost, equipCost


def handle_unlock(fake_server, requestID, cmd, args):
	"""CMD_UNLOCK (201): research. Args: (vehTypeCompDescr, unlockIdx, 0)."""
	if not career.is_active():
		return handle_unknown(fake_server, requestID, cmd, args)
	from gui.mods.offhangar.state import get_account_premium_state, update_account_premium_state
	res = career.unlock(args[0], args[1], get_account_premium_state()['freeXP']) if len(args) >= 2 else None
	if res is None:
		return _unavailable('UNLOCK_REFUSED')
	unlocked, vehXP, freeXP, isElite = res
	update_account_premium_state(free_xp=freeXP)
	stats = {'unlocks': unlocked, 'vehTypeXP': {args[0]: vehXP}, 'freeXP': freeXP}
	if isElite:
		stats['eliteVehicles'] = set([args[0]])
	return _success_with_update({'stats': stats})


def handle_buy_vehicle(fake_server, requestID, cmd, args):
	"""CMD_BUY_VEHICLE (301). Args: (shopRev, vehTypeCompDescr, flags, tmanCostTypeIdx).
	The tank comes with the crew every offline tank has; the crew options are ignored."""
	if not career.is_active():
		return handle_unknown(fake_server, requestID, cmd, args)
	from gui.mods.offhangar.state import get_account_premium_state
	vehCD = args[1] if len(args) > 1 else 0
	price = _career_price(vehCD) if vehCD else None
	# price[1]: premium tanks (gold) are not part of the career for now
	if price is None or price[1] or get_account_premium_state()['credits'] < price[0] or not career.buy_vehicle(vehCD):
		return _unavailable('BUY_VEHICLE_REFUSED')
	paid = _career_money(-price[0])
	inventory = getOfflineInventory()['inventory']
	for vehInvID, strCD in inventory[ITEM_TYPE_INDICES['vehicle']]['compDescr'].items():
		if vehicles.getVehicleType(strCD).compactDescr == vehCD:
			return _success_with_update(_merge_diff(_career_vehicle_diff(vehInvID, inventory), paid))
	return _unavailable('BUY_VEHICLE_REFUSED')


def handle_sell_vehicle(fake_server, requestID, cmd, args):
	"""CMD_SELL_VEHICLE (304). Args: ([shopRev, vehInvID, flags, ...],). The tank goes
	with crew and fitting for half its shop price; the fitted modules are not paid out."""
	if not career.is_active():
		return handle_unknown(fake_server, requestID, cmd, args)
	arr = args[0] if len(args) == 1 and isinstance(args[0], (list, tuple)) else args
	inventory = _get_inventory_data()
	vehInvID = arr[1] if len(arr) > 1 else None
	strCD = (_get_vehicle_data() or {}).get('compDescr', {}).get(vehInvID)
	if not strCD:
		return _unavailable('SELL_VEHICLE_REFUSED')
	vehCD = vehicles.getVehicleType(strCD).compactDescr
	diff = _career_removed(_career_vehicle_diff(vehInvID, inventory))
	if not career.sell_vehicle(vehCD, vehInvID):
		return _unavailable('SELL_VEHICLE_REFUSED')
	price = _career_price(vehCD) or (0, 0)
	result = _success_with_update(_merge_diff(diff, _career_money(int(price[0] * career.SELL_PRICE_FACTOR))))
	# the saved barracks must forget the crew too, or the next login brings it back
	save_item_state(inventory, ITEM_TYPE_INDICES['tankman'])
	return result


def handle_sell_item(fake_server, requestID, cmd, args):
	"""CMD_SELL_ITEM (305). Args: (shopRev, itemTypeIdx, compactDescr, count)."""
	if not career.is_active():
		return handle_unknown(fake_server, requestID, cmd, args)
	invData = _get_inventory_data()
	if invData is None or len(args) < 4:
		return _unavailable('SELL_ITEM_REFUSED')
	itemTypeIdx, compactDescr, count = args[1], args[2], int(args[3] or 0)
	bucket = invData.get(itemTypeIdx)
	have = int(bucket.get(compactDescr, 0) or 0) if isinstance(bucket, dict) else 0
	price = _career_price(compactDescr)
	if price is None or not 0 < count <= have:
		return _unavailable('SELL_ITEM_REFUSED')
	left = have - count
	if left:
		bucket[compactDescr] = left
	else:
		del bucket[compactDescr]
	save_item_state(invData, itemTypeIdx)
	# an item that costs gold sells for credits at the exchange rate, like in the game
	value = int((price[0] + price[1] * _CAREER_GOLD_TO_CREDITS) * career.SELL_PRICE_FACTOR) * count
	return _success_with_update(_merge_diff(
		{'inventory': {itemTypeIdx: {compactDescr: left or None}}}, _career_money(value)))


def configure_router(router):
	global _ACCOUNT_CMD_INDEX
	_ACCOUNT_CMD_INDEX = {}
	for name in dir(AccountCommands):
		if not name.startswith('CMD_'):
			continue
		value = getattr(AccountCommands, name, None)
		if isinstance(value, int):
			_ACCOUNT_CMD_INDEX[value] = name

	enqueueDebug = []
	for name in dir(AccountCommands):
		if not name.startswith('CMD_'):
			continue
		if 'ENQUEUE' not in name:
			continue
		val = getattr(AccountCommands, name, None)
		if isinstance(val, int):
			enqueueDebug.append((name, val))
	LOG_DEBUG('AccountCommands.CMD_ENQUEUE_*', enqueueDebug)

	cmd501Names = sorted(
		n for n in dir(AccountCommands)
		if n.startswith('CMD_') and getattr(AccountCommands, n, None) == 501
	)
	LOG_DEBUG('AccountCommands.cmdId_501', cmd501Names)
	fittingDebug = []
	for name in ('CMD_BUY_ITEM', 'CMD_BUY_AND_EQUIP_ITEM', 'CMD_EQUIP', 'CMD_EQUIP_OPTDEV', 'CMD_EQUIP_SHELLS', 'CMD_EQUIP_EQS', 'CMD_SET_AND_FILL_LAYOUTS', 'CMD_VEH_SETTINGS'):
		if hasattr(AccountCommands, name):
			fittingDebug.append((name, getattr(AccountCommands, name)))
	LOG_DEBUG('AccountCommands.fitting', fittingDebug)


	if CMD_ENQUEUE_RANDOM == CMD_REQ_SERVER_STATS:
		router.register(CMD_REQ_SERVER_STATS, handle_stats_or_enqueue_collision)
	else:
		if CMD_REQ_SERVER_STATS is not None:
			router.register(CMD_REQ_SERVER_STATS, handle_server_stats)
		if CMD_ENQUEUE_RANDOM is not None:
			router.register(CMD_ENQUEUE_RANDOM, handle_enqueue_random)

	CMD_ENQUEUE_TUTORIAL = getattr(AccountCommands, 'CMD_ENQUEUE_TUTORIAL', None)
	if CMD_ENQUEUE_TUTORIAL is not None:
		router.register(CMD_ENQUEUE_TUTORIAL, handle_enqueue_random)

	for _cmd, _handler in (
		(CMD_COMPLETE_TUTORIAL, handle_complete_tutorial),
		(CMD_SYNC_DATA, handle_sync_data),
		(CMD_SYNC_SHOP, handle_sync_shop),
		(CMD_SYNC_DOSSIERS, handle_sync_dossiers),
		(CMD_SET_LANGUAGE, handle_set_language),
		(CMD_BUY_ITEM, handle_buy_item),
		(CMD_BUY_AND_EQUIP_ITEM, handle_buy_and_equip_item),
		(CMD_EQUIP, handle_equip_module),
		(CMD_EQUIP_OPTDEV, handle_equip_optional_device),
		(CMD_EQUIP_SHELLS, handle_equip_shells),
		(CMD_EQUIP_EQS, handle_equip_equipments),
		(CMD_SET_AND_FILL_LAYOUTS, handle_set_and_fill_layouts),
		(CMD_VEH_SETTINGS, handle_vehicle_settings)
	):
		if _cmd is not None:
			router.register(_cmd, _handler)
	# Battle flow + possible follow-up commands.
	# Real money commands of THIS client, resolved by name so a future client cannot
	# shift them. Registered BEFORE the prebattle ones: the router keeps the first
	# registration for an id (command_router.py:24-27).
	for _pname, _phandler in (
		('CMD_PREMIUM', handle_buy_premium),
		('CMD_BUY_SLOT', handle_buy_slot),
		('CMD_BUY_BERTHS', handle_buy_berths),
		('CMD_EXCHANGE', handle_exchange_gold),
		('CMD_UNLOCK', handle_unlock),
		('CMD_BUY_VEHICLE', handle_buy_vehicle),
		('CMD_SELL_VEHICLE', handle_sell_vehicle),
		('CMD_SELL_ITEM', handle_sell_item),
	):
		_pid = getattr(AccountCommands, _pname, None)
		if _pid is not None and _pid != CMD_ENQUEUE_RANDOM:
			router.register(_pid, _phandler)
	if _offh_deny_purchase_cfg():
		for _pname in ('CMD_FREE_XP_CONV',):
			_pid = getattr(AccountCommands, _pname, None)
			if _pid is None:
				continue
			router.register(_pid, handle_unavailable)
			LOG_DEBUG('CommandRouter.deny', _pname, _pid)
	if CMD_PREBATTLE_ACTION is not None:
		router.register(CMD_PREBATTLE_ACTION, handle_prebattle)
	if CMD_ARENA_LIST is not None:
		router.register(CMD_ARENA_LIST, handle_prebattle)
	for _cmd, _handler in (
		(CMD_REQ_QUEUE_INFO, handle_queue_info),
		(CMD_TMAN_ADD_SKILL, handle_tman_add_skill),
		(CMD_TMAN_DROP_SKILLS, handle_tman_drop_skills),
		(CMD_VEH_CAMOUFLAGE, handle_customization),
		(CMD_VEH_HORN, handle_customization),
		(CMD_VEH_EMBLEM, handle_customization),
		(CMD_VEH_INSCRIPTION, handle_customization)
	):
		if _cmd is not None:
			router.register(_cmd, _handler)

	router.set_fallback(handle_unknown)


def _debug_player_methods():
    import BigWorld
    p = BigWorld.player()
    from gui.mods.offhangar.logging import LOG_DEBUG
    LOG_DEBUG('Player methods:', dir(p))

from gui.Scaleform.TechnicalMaintenance import TechnicalMaintenance
import adisp
