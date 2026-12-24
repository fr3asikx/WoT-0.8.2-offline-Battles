# -*- coding: utf-8 -*-
"""Runs under a stock Python 2.7 or 3.x:  python tests/test_language.py"""
import io
import json
import os
import re
import sys
import types
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'offhangar', 'core'))
import cbt_profiles_and_locale as loc  # noqa: E402

if sys.version_info[0] > 2:
	loc.unicode = str

CONFIG = {}
for _name in ('gui', 'gui.mods', 'gui.mods.offhangar', 'gui.mods.offhangar._constants', 'helpers'):
	sys.modules[_name] = types.ModuleType(_name)
sys.modules['gui.mods.offhangar._constants'].CONFIG_OPTIONS = CONFIG


def read(*path):
	with io.open(os.path.join(ROOT, *path), encoding='utf-8-sig') as f:
		return json.load(f)


class LanguageTest(unittest.TestCase):
	def pick(self, chosen, client):
		CONFIG['language_override'] = chosen
		sys.modules['helpers'].getClientLanguage = lambda: client
		return loc.detect_client_language(force_refresh=True)

	def test_choice_beats_the_client_and_automatic_follows_it(self):
		self.assertEqual(self.pick('de', 'ru'), 'de')
		self.assertEqual(self.pick('en', 'ru'), 'en')
		self.assertEqual(self.pick('', 'ru'), 'ru')
		self.assertEqual(self.pick('', 'de'), 'de')
		self.assertEqual(self.pick('', 'pl'), 'en')
		self.assertEqual(self.pick('xx', 'pl'), 'en')

	def test_missing_text_falls_back_to_english(self):
		self.pick('de', 'ru')
		self.assertEqual(loc.tr('welcome_title'), loc.CBT_STRINGS['en']['welcome_title'])
		self.assertIn(u'„Bob“', loc.tr('login_hint_existing', nick=u'Bob'))

	def test_launcher_and_scenarios_have_every_language(self):
		texts = read('launcher', 'offhangar_launcher', 'launcher_lang.json')
		for lang in ('ru', 'de'):
			self.assertEqual(set(texts[lang]), set(texts['en']))
			for key, text in texts[lang].items():
				self.assertEqual(sorted(re.findall(r'\{\d\}', text)), sorted(re.findall(r'\{\d\}', texts['en'][key])), key)
		for name in os.listdir(os.path.join(ROOT, 'offhangar', 'presets')):
			data = read('offhangar', 'presets', name)
			for part in ('title', 'description'):
				self.assertEqual(set(data[part]), set(['en', 'ru', 'de']), name)


if __name__ == '__main__':
	unittest.main()
