# -*- coding: utf-8 -*-
"""Runs under a stock Python 2.6+ or 3.x:  python tests/test_career.py

Only the pure rules of career.py; everything that needs the game is not imported at
module level there.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'offhangar', 'core'))
import career  # noqa: E402


class CareerRulesTest(unittest.TestCase):
	def test_server_name_selects_the_mode(self):
		self.assertTrue(career.is_career_server(career.CAREER_SERVER_NAME))
		for host in ('Offline Battles 2.0', 'W.o.T OB2.0 CBT', '', None):
			self.assertFalse(career.is_career_server(host))

	def test_career_save_does_not_depend_on_the_nickname(self):
		folder = os.path.join('offhangar_user', 'profiles')
		for nick in ('nick', 'another_name'):
			self.assertEqual(career.state_path(os.path.join(folder, nick + '_state.dat')),
				os.path.join(folder, 'career_state.dat'))

	def test_the_last_played_per_nickname_career_is_taken_over(self):
		files = [('a_state.dat', 50), ('a_state_career.dat', 10), ('b_state_career.dat', 30), ('x.prof', 99)]
		self.assertEqual(career.newest_old_save(files), 'b_state_career.dat')
		self.assertEqual(career.newest_old_save([('a_state.dat', 50)]), None)

	def test_start_has_the_start_money_and_no_premium(self):
		meta = career.start_account_meta()
		self.assertEqual((meta['credits'], meta['gold']), (career.START_CREDITS, career.START_GOLD))
		self.assertEqual((meta['freeXP'], meta['premiumExpiryTime']), (0, 0))

	def test_artillery_in_every_third_battle(self):
		rolls = [career.roll_spgs(i / 300.0) for i in range(300)]
		self.assertEqual((rolls.count(2), rolls.count(0)), (100, 200))

	def test_gold_only_for_enemy_artillery_the_player_destroyed(self):
		def veh(team, cd, killer):
			return {'team': team, 'typeCompDescr': cd, 'killerID': killer}
		spg, tank = 1, 2
		results = {10: veh(1, tank, 0), 11: veh(1, spg, 10), 12: veh(1, tank, 0),
			20: veh(2, spg, 10), 21: veh(2, spg, 10), 22: veh(2, tank, 10), 23: veh(2, spg, 12), 24: veh(2, spg, 0)}
		self.assertEqual(career.spg_gold(results, 10, lambda cd: cd == spg), 10)
		self.assertEqual(career.spg_gold(results, 12, lambda cd: cd == spg), 5)

	def test_only_real_tier_one_tanks_bought_for_credits_are_starters(self):
		self.assertTrue(career.is_starter(1, frozenset(['lightTank']), 'ussr:MS-1'))
		self.assertFalse(career.is_starter(2, frozenset(['lightTank']), 'ussr:BT-2'))
		self.assertFalse(career.is_starter(1, frozenset(['lightTank', 'premium']), 'ussr:X'))
		self.assertFalse(career.is_starter(1, frozenset(['lightTank']), 'ussr:Observer'))
		self.assertFalse(career.is_starter(1, frozenset(['lightTank', 'observer']), 'ussr:X'))

	def test_research_takes_tank_xp_first_then_free_xp(self):
		self.assertEqual(career.pay_xp(100, 250, 40), (150, 40))
		self.assertEqual(career.pay_xp(100, 70, 40), (0, 10))
		self.assertEqual(career.pay_xp(100, 100, 0), (0, 0))
		self.assertEqual(career.pay_xp(100, 50, 49), None)

	def test_projected_ending_favours_the_stronger_side(self):
		# 3000 against 1000 hit points: 9 to 1, so 90 %
		self.assertTrue(career.project_winner(3000, 1000, 0.89))
		self.assertFalse(career.project_winner(3000, 1000, 0.91))
		self.assertTrue(career.project_winner(1000, 1000, 0.49))
		self.assertFalse(career.project_winner(1000, 1000, 0.51))
		# nobody left on the player's side: lost whatever the roll
		self.assertFalse(career.project_winner(0, 1000, 0.0))

	def test_a_tank_left_behind_is_locked_for_one_to_seven_minutes(self):
		self.assertEqual(career.walkout_lock_seconds(120, 0.0), 60.0)
		self.assertEqual(career.walkout_lock_seconds(120, 1.0), 420.0)
		self.assertEqual(career.walkout_lock_seconds(120, 0.5), 240.0)
		# two minutes before the 15 minute clock runs out: at most those two minutes
		self.assertEqual(career.walkout_lock_seconds(780, 1.0), 120.0)
		# and never less than one minute
		self.assertEqual(career.walkout_lock_seconds(890, 1.0), 60.0)

	def test_battle_income_subtracts_repair_and_ammo_and_never_goes_negative(self):
		self.assertEqual(career.battle_income(1000, 5000, 1200, 800), 4000)
		self.assertEqual(career.battle_income(100, 1500, 3000, 900), 0)


if __name__ == '__main__':
	unittest.main()
