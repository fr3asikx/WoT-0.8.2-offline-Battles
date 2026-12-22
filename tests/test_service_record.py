# -*- coding: utf-8 -*-
"""Runs under a stock Python 2.6+ or 3.x:  python tests/test_service_record.py

The service record (battles, wins, medals) has to survive an update of the mod.
"""
import io
import os
import shutil
import sys
import tempfile
import types
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(ROOT, 'offhangar', 'core'))
import paths  # noqa: E402

for name in ('gui', 'gui.mods', 'gui.mods.offhangar'):
	sys.modules[name] = types.ModuleType(name)
sys.modules['gui.mods.offhangar'].paths = paths


def write(path, text):
	if not os.path.isdir(os.path.dirname(path)):
		os.makedirs(os.path.dirname(path))
	with open(path, 'w') as f:
		f.write(text)


def read(path):
	with open(path) as f:
		return f.read()


class ServiceRecordTest(unittest.TestCase):
	def setUp(self):
		self.back = os.getcwd()
		self.game = tempfile.mkdtemp()
		os.chdir(self.game)
		with io.open(os.path.join(ROOT, 'offhangar', 'ui', 'data.py'), encoding='utf-8') as f:
			text = f.read()
		start = text.index('def _get_persist_stats_path')
		names = {'os': os, '__file__': os.path.join(self.game, 'mod', 'ui', 'data.py')}
		exec(compile(text[start:text.index('\ndef ', start)], 'data.py', 'exec'), names)
		self.path = names['_get_persist_stats_path']
		self.old = os.path.join(self.game, 'mod', 'offhangar_user', 'account_stats.json')

	def tearDown(self):
		os.chdir(self.back)
		shutil.rmtree(self.game)

	def test_new_player_starts_without_a_record(self):
		self.assertFalse(os.path.exists(self.path()))

	def test_record_of_an_older_version_is_taken_over_once(self):
		write(self.old, '48 battles')
		self.assertEqual(read(self.path()), '48 battles')
		write(self.path(), '49 battles')
		self.assertEqual(read(self.path()), '49 battles')

	def test_record_is_outside_the_mod_folder(self):
		self.assertEqual(self.path(), os.path.join('offhangar_user', 'account_stats.json'))


if __name__ == '__main__':
	unittest.main()
