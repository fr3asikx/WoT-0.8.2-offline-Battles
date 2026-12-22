# -*- coding: utf-8 -*-
"""Runs under a stock Python 2.6+ or 3.x:  python tests/test_server_switch.py

Both servers of the login page in one game session: log out, pick the other one, log in.
"""
import io
import os
import sys
import types
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'offhangar', 'core'))
import career  # noqa: E402


def read(*path):
	with io.open(os.path.join(ROOT, *path), encoding='utf-8') as f:
		return f.read()


def run(text, names):
	exec(compile(text, 'main script', 'exec'), names)


def module(name, **content):
	mod = sys.modules[name] = types.ModuleType(name)
	mod.__dict__.update(content)
	return mod


class Manager(object):
	"""Like the game's connectionManager: connect() starts with disconnect()."""
	def connect(self, url):
		self.disconnect()

	def disconnect(self):
		pass


class Part(object):
	def __init__(self):
		self.calls = []

	def synchronize(self, full, data):
		self.calls.append((full, data))


class ServerSwitchTest(unittest.TestCase):
	def test_only_a_log_out_brings_back_the_login_page(self):
		for path in (('mod_offhangar.py',), ('offhangar', 'mod_offhangar.py')):
			text = read(*path)
			shown = []
			windows = module('gui.WindowsManager', g_windowsManager=module(
				'windows', battleWindow=None, showLogin=lambda: shown.append(1)))
			module('gui', WindowsManager=windows)
			manager = Manager()
			run(text[text.index("try:\n\tif hasattr(connectionManager, 'disconnect'):"):], {
				'connectionManager': manager, 'BigWorld': module('BigWorld', callback=lambda wait, call: call())})
			manager.connect('server')
			self.assertEqual((shown, manager.offh_logged_out), ([], False))
			manager.disconnect()
			self.assertEqual((shown, manager.offh_logged_out), ([1], True))

	def test_a_quick_log_out_keeps_the_login_page(self):
		# the timer of the last login fires after the player has logged out again
		text = read('offhangar', 'offline_battle.py')
		start = text.index('def _offh_hangar_iface_check')
		names = {'LOG_DEBUG': lambda *a: None, 'LOG_NOTE': lambda *a: None, '_offh_hangar_iface_cfg': lambda: True}
		run(text[start:text.index('\n# The destructible call sites', start)], names)
		module('BigWorld', time=lambda: 100.0, callback=lambda wait, call: None)
		for page, logged_out, forced in (('login', True, 0), ('login', False, 1), ('techtree', False, 0)):
			loaded = []
			window = module('window', currentInterface=page, onLoadInit=lambda *a: loaded.append(a))
			windows = module('gui.WindowsManager', g_windowsManager=module('windows', window=window))
			module('gui', WindowsManager=windows)
			module('ConnectionManager', connectionManager=module('manager', offh_logged_out=logged_out))
			names['_offh_hangar_iface_check']('login+2.50s')
			self.assertEqual(len(loaded), forced, (page, logged_out))

	def test_a_battle_does_not_load_the_second_main_script(self):
		# importing it runs it: every hook twice, and CBT gone from the server list
		self.assertFalse('from gui.mods.offhangar.mod_offhangar import' in read('offhangar', 'offline_battle.py'))

	def test_the_previous_garage_is_replaced_even_without_an_account(self):
		for name in ('gui', 'gui.mods', 'gui.mods.offhangar'):
			module(name)
		module('BigWorld', player=lambda: None)  # after a battle the log out ends the account
		module('CurrentVehicle', g_currentVehicle=None)
		module('gui.mods.offhangar.data', getOfflineInventory=lambda: 'garage', getOfflineStats=lambda: {'stats': {}})
		module('gui.mods.offhangar.session_guards', normalize_offline_stats=lambda stats: None)
		module('gui.mods.offhangar.state', load_selected_vehicle=lambda: 5)
		store = module('store', inventory=Part(), stats=Part())
		account = module('Account', g_accountRepository=None)
		career._resync_account()  # first login: nothing there yet
		account.g_accountRepository = store
		career._resync_account()
		self.assertEqual(store.inventory.calls, [(True, 'garage')])
		self.assertEqual(store.stats.calls, [(True, {'stats': {}})])


if __name__ == '__main__':
	unittest.main()
