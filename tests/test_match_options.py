# -*- coding: utf-8 -*-
"""Runs under a stock Python 2.7 or 3.x:  python tests/test_match_options.py"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'offhangar', 'core'))
import match_options as mo  # noqa: E402

PRESETS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'offhangar', 'presets')


class DifficultyTest(unittest.TestCase):
	def test_default_is_shipped_hardmode(self):
		self.assertEqual(mo.difficulty_setting({}, 'enemies'), 'hard')
		self.assertEqual(mo.difficulty_setting(None, 'allies'), 'hard')
		self.assertEqual(mo.difficulty_setting({'bot_difficulty_allies': 'nightmare'}, 'allies'), 'hard')

	def test_each_side_has_its_own_key(self):
		cfg = {'bot_difficulty_allies': 'medium', 'bot_difficulty_enemies': 'Easy '}
		self.assertEqual(mo.difficulty_setting(cfg, 'enemies'), 'easy')
		self.assertEqual(mo.difficulty_setting(cfg, 'allies'), 'medium')
		# a stale 2.0-era general key must not change anything
		self.assertEqual(mo.difficulty_setting({'bot_difficulty': 'mixed'}, 'enemies'), 'hard')

	def test_mixed_roll_covers_all_tiers(self):
		self.assertEqual(mo.roll_tier('mixed', 0.0), 'easy')
		self.assertEqual(mo.roll_tier('mixed', 0.5), 'medium')
		self.assertEqual(mo.roll_tier('mixed', 0.99), 'hard')
		self.assertEqual(mo.roll_tier('easy', 0.99), 'easy')
		self.assertEqual(mo.roll_tier('junk', 0.1), 'hard')

	def test_hard_skill_matches_shipped_formula(self):
		# offline_battle.py shipped: 0.82 * uniform(0.88, 0.98) and 0.92 * uniform(0.92, 0.98)
		low = mo.skill_roll('hard', 0.0, 0.0)
		high = mo.skill_roll('hard', 1.0, 1.0)
		self.assertAlmostEqual(low['aim_mult'], 0.82 * 0.88)
		self.assertAlmostEqual(high['aim_mult'], 0.82 * 0.98)
		self.assertAlmostEqual(low['reload_mult'], 0.92 * 0.92)
		self.assertAlmostEqual(high['reload_mult'], 0.92 * 0.98)

	def test_easier_tiers_are_worse_and_clamped(self):
		easy = mo.skill_roll('easy', 0.5, 0.5, crew_factor=1.2)
		medium = mo.skill_roll('medium', 0.5, 0.5, crew_factor=1.07)
		hard = mo.skill_roll('hard', 0.5, 0.5, crew_factor=0.89)
		self.assertTrue(easy['aim_mult'] > medium['aim_mult'] > hard['aim_mult'])
		self.assertTrue(easy['reload_mult'] > medium['reload_mult'] > hard['reload_mult'])
		worst = mo.skill_roll('easy', 1.0, 1.0, crew_factor=9.0)
		self.assertEqual((worst['aim_mult'], worst['reload_mult']), (2.5, 1.6))
		self.assertEqual(mo.skill_roll('junk', 0.5, 0.5)['tier'], 'hard')

	def test_crew_ranges_are_ordered(self):
		self.assertEqual(mo.crew_level_range('hard'), (1.15, 1.22))
		self.assertTrue(mo.crew_level_range('easy')[1] < mo.crew_level_range('medium')[0])


class TeamSizeTest(unittest.TestCase):
	def test_defaults_follow_bots_per_team(self):
		self.assertEqual(mo.team_sizes({}, 15), (15, 15))
		self.assertEqual(mo.team_sizes({'team_size_allies': 0, 'team_size_enemies': 'x'}, 7), (7, 7))

	def test_override_and_clamp(self):
		self.assertEqual(mo.team_sizes({'team_size_allies': 1, 'team_size_enemies': 10}, 15), (1, 10))
		self.assertEqual(mo.team_sizes({'team_size_enemies': 29}, 5), (5, 15))
		self.assertEqual(mo.team_sizes({'team_size_allies': -3}, 5), (5, 5))


class EconomyTest(unittest.TestCase):
	def test_default_and_bad_values(self):
		self.assertEqual(mo.economy_factors({}), (1.0, 1.0))
		self.assertEqual(mo.economy_factors({'economy_xp_factor': 0, 'economy_credits_factor': 'abc'}), (1.0, 1.0))

	def test_factors_clamp_and_preset_bonus(self):
		cfg = {'economy_xp_factor': 2, 'economy_credits_factor': 0.5}
		self.assertEqual(mo.economy_factors(cfg), (2.0, 0.5))
		preset = {'reward_factor': 2.0}
		self.assertEqual(mo.economy_factors(cfg, preset, player_won=True), (4.0, 1.0))
		self.assertEqual(mo.economy_factors(cfg, preset, player_won=False), (2.0, 0.5))
		self.assertEqual(mo.economy_factors({'economy_xp_factor': 500, 'economy_credits_factor': 0.001}), (10.0, 0.1))


class ClanTagTest(unittest.TestCase):
	def test_off_by_default(self):
		self.assertEqual(mo.clan_tag('Nagibator2012', {}), '')

	def test_stable_and_partial(self):
		cfg = {'bot_clan_tags': True}
		names = ['Bot_%d' % i for i in range(400)]
		tags = [mo.clan_tag(n, cfg) for n in names]
		self.assertEqual(tags, [mo.clan_tag(n, cfg) for n in names])
		tagged = [t for t in tags if t]
		self.assertTrue(0.25 * len(names) < len(tagged) < 0.55 * len(names))
		for tag in tagged:
			self.assertTrue(tag in mo.CLAN_TAGS and 2 <= len(tag) <= 5)
		self.assertEqual(mo.clan_tag('', cfg), '')
		self.assertEqual(mo.clan_tag(None, cfg), '')


class PresetTest(unittest.TestCase):
	def test_id_must_be_a_safe_file_name(self):
		self.assertEqual(mo.preset_id({'battle_preset': 'Prokhorovka_1943'}), 'prokhorovka_1943')
		for bad in ('', '../config', 'a/b', 'a\\b', 'x.json', 'a b', None, 5, 'y' * 60):
			self.assertEqual(mo.preset_id({'battle_preset': bad}), '')

	def test_normalize_keeps_only_valid_vehicles(self):
		preset = mo.normalize_preset({
			'map': '05_Prohorovka', 'gameplay': 'CTF', 'reward_factor': 99,
			'allies': ['ussr:T-34', 'no colon', 7, 'ussr:T-34'],
			'enemies': ['germany:PzVI'] * 20,
			'boss': {'side': 'enemies', 'index': 0, 'hp_factor': 7},
		}, 'p1')
		self.assertEqual(preset['allies'], ['ussr:T-34', 'ussr:T-34'])
		self.assertEqual(len(preset['enemies']), mo.MAX_TEAM)
		self.assertEqual((preset['map'], preset['gameplay'], preset['reward_factor']), ('05_prohorovka', 'ctf', 5.0))
		self.assertEqual(mo.boss_hp_factor(preset, 'enemies', 0), 7.0)
		self.assertEqual(mo.boss_hp_factor(preset, 'enemies', 1), 1.0)
		self.assertEqual(mo.boss_hp_factor(preset, 'allies', 0), 1.0)
		self.assertEqual(mo.boss_hp_factor(None, 'enemies', 0), 1.0)

	def test_empty_allies_means_alone_and_missing_side_means_matchmaker(self):
		alone = mo.normalize_preset({'allies': [], 'enemies': ['ussr:MS-1']})
		self.assertEqual(alone['allies'], [])
		only_enemies = mo.normalize_preset({'enemies': ['ussr:MS-1']})
		self.assertTrue(only_enemies['allies'] is None)

	def test_rejects_unusable_presets(self):
		for bad in (None, [], {}, {'map': 'x'}, {'enemies': []}, {'enemies': ['bad name']}, {'enemies': 'ussr:MS-1'}):
			self.assertTrue(mo.normalize_preset(bad) is None)

	def test_boss_outside_lineup_is_ignored(self):
		preset = mo.normalize_preset({'enemies': ['germany:Maus'], 'boss': {'index': 3, 'hp_factor': 9}})
		self.assertEqual(preset['boss_hp_factor'], 1.0)

	def test_load_preset_from_disk(self):
		folder = tempfile.mkdtemp()
		try:
			with open(os.path.join(folder, 'demo.json'), 'wb') as handle:
				handle.write(json.dumps({'enemies': ['germany:Maus'], 'title': {'ru': u'Маус'}}).encode('utf-8'))
			with open(os.path.join(folder, 'broken.json'), 'wb') as handle:
				handle.write(b'{not json')
			self.assertEqual(mo.load_preset({'battle_preset': 'demo'}, folder)['enemies'], ['germany:Maus'])
			self.assertTrue(mo.load_preset({'battle_preset': 'broken'}, folder) is None)
			self.assertTrue(mo.load_preset({'battle_preset': 'missing'}, folder) is None)
			self.assertTrue(mo.load_preset({}, folder) is None)
		finally:
			shutil.rmtree(folder)

	def test_shipped_presets_are_valid(self):
		names = [n for n in os.listdir(PRESETS_DIR) if n.endswith('.json')]
		self.assertTrue(names)
		for name in names:
			pid = name[:-5]
			self.assertEqual(mo.preset_id({'battle_preset': pid}), pid)
			preset = mo.load_preset({'battle_preset': pid}, PRESETS_DIR)
			self.assertTrue(preset is not None, name)
			self.assertTrue(preset['enemies'], name)


class ChatCommandTest(unittest.TestCase):
	def test_parse(self):
		self.assertEqual(mo.parse_chat_command('  /HP 500 '), ('/hp', ['500']))
		self.assertEqual(mo.parse_chat_command('/restart_ai'), ('/restart_ai', []))
		for plain in ('hello', '', '/', None, 5):
			self.assertTrue(mo.parse_chat_command(plain) is None)


if __name__ == '__main__':
	unittest.main()
