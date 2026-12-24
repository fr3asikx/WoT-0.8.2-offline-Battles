# -*- coding: utf-8 -*-
"""Runs under a stock Python 2.6+ or 3.x:  python tests/test_career_supplies.py

command_handlers.py needs the game to import, so career_settle_battle is cut out of
the file and run against stand-ins for the inventory and the shop.
"""
import io
import os
import re
import unittest

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'offhangar', 'ui', 'command_handlers.py')
VEH_INV_ID, SHELL_A, SHELL_B, KIT = 7, 100, 200, 500


class _Flags(object):
	AUTO_LOAD = 4
	AUTO_EQUIP = 8


class _AccountCommands(object):
	VEHICLE_SETTINGS_FLAG = _Flags


def _load(ns, name='career_settle_battle'):
	# on its own, without lambdas around it: Python 2 refuses exec next to closures
	text = io.open(SRC, encoding='utf-8').read()
	body = re.search(r'^def %s\(.*?(?=^def |\Z)' % name, text, re.S | re.M).group(0)
	exec(body.replace('import items.tankmen', 'pass'), ns)
	return ns[name]


class _Tankman(object):
	"""Stand-in for the game's TankmanDescr: its compact descriptor is just its XP."""
	def __init__(self, compactDescr):
		self.xp = compactDescr

	def addXP(self, xp):
		self.xp += xp

	def makeCompactDescr(self):
		return self.xp


class _Items(object):
	class tankmen(object):
		TankmanDescr = _Tankman


class TrainCrewTest(unittest.TestCase):
	def test_every_crew_member_of_the_tank_gets_the_battle_xp(self):
		inventory = {8: {'compDescr': {1: 100, 2: 200, 3: 300}}}
		saved = []
		train = _load({
			'items': _Items, 'ITEM_TYPE_INDICES': {'tankman': 8},
			'_get_inventory_data': lambda: inventory,
			'_get_vehicle_data': lambda: {'crew': {VEH_INV_ID: [1, 2]}},
			'_career_inv_ids': lambda vehCDs: [VEH_INV_ID],
			'save_item_state': lambda invData, typeIdx: saved.append(typeIdx),
		}, 'career_train_crew')
		self.assertEqual(train(1, 50), {'inventory': {8: {'compDescr': {1: 150, 2: 250}}}})
		# tankman 3 sits in another tank and is left alone
		self.assertEqual(inventory[8]['compDescr'], {1: 150, 2: 250, 3: 300})
		self.assertEqual(saved, [8])
		self.assertEqual(train(1, 0), None)


class SettleBattleTest(unittest.TestCase):
	def setUp(self):
		self.vehData = {
			'settings': {VEH_INV_ID: 0},
			'shells': {VEH_INV_ID: [SHELL_A, 40, SHELL_B, 10]},
			'eqs': {VEH_INV_ID: [KIT, 0, 0]},
		}
		self.bought = []
		self.can_pay = True
		settle = _load({
			'ITEM_TYPE_INDICES': {'vehicle': 1},
			'_merge_diff': lambda a, b: b if not a else a,
			'AccountCommands': _AccountCommands,
			'_get_vehicle_data': lambda: self.vehData,
			'_career_inv_ids': lambda vehCDs: [VEH_INV_ID],
			'_career_change_supplies': self._buy,
			'_persist_vehicle': lambda vehInvID: None,
		})
		# the third value is the update for the client; the costs are what is checked here
		self.settle = lambda *args: settle(*args)[:2]

	def _buy(self, changes):
		if not self.can_pay:
			return None
		self.bought.append(dict(changes))
		return None, 10 * sum(changes.values())

	def test_without_automatic_resupply_what_was_used_is_gone(self):
		# 15 of shell A fired, the kit in slot 0 used; the gun lists its shells the other way round
		self.assertEqual(self.settle(1, [SHELL_B, 10, SHELL_A, 25], [0]), (0, 0))
		self.assertEqual(self.vehData['shells'][VEH_INV_ID], [SHELL_A, 25, SHELL_B, 10])
		self.assertEqual(self.vehData['eqs'][VEH_INV_ID], [0, 0, 0])
		self.assertEqual(self.bought, [])

	def test_with_automatic_resupply_it_is_bought_back_and_paid(self):
		self.vehData['settings'][VEH_INV_ID] = _Flags.AUTO_LOAD | _Flags.AUTO_EQUIP
		self.assertEqual(self.settle(1, [SHELL_B, 10, SHELL_A, 25], [0]), (150, 10))
		self.assertEqual(self.vehData['shells'][VEH_INV_ID], [SHELL_A, 40, SHELL_B, 10])
		self.assertEqual(self.vehData['eqs'][VEH_INV_ID], [KIT, 0, 0])
		self.assertEqual(self.bought, [{SHELL_A: 15}, {KIT: 1}])

	def test_each_switch_works_on_its_own(self):
		self.vehData['settings'][VEH_INV_ID] = _Flags.AUTO_LOAD
		self.assertEqual(self.settle(1, [SHELL_B, 10, SHELL_A, 25], [0]), (150, 0))
		self.assertEqual(self.vehData['shells'][VEH_INV_ID], [SHELL_A, 40, SHELL_B, 10])
		self.assertEqual(self.vehData['eqs'][VEH_INV_ID], [0, 0, 0])

	def test_resupply_that_cannot_be_paid_leaves_the_tank_short(self):
		self.vehData['settings'][VEH_INV_ID] = _Flags.AUTO_LOAD | _Flags.AUTO_EQUIP
		self.can_pay = False
		self.assertEqual(self.settle(1, [SHELL_B, 10, SHELL_A, 25], [0]), (0, 0))
		self.assertEqual(self.vehData['shells'][VEH_INV_ID], [SHELL_A, 25, SHELL_B, 10])
		self.assertEqual(self.vehData['eqs'][VEH_INV_ID], [0, 0, 0])


if __name__ == '__main__':
	unittest.main()
