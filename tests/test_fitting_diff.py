# -*- coding: utf-8 -*-
"""Runs under a stock Python 2.6+ or 3.x:  python tests/test_fitting_diff.py

command_handlers.py needs the game (BigWorld) to import, so the one pure function
is cut out of the file and run on its own.
"""
import io
import os
import re
import unittest

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'offhangar', 'ui', 'command_handlers.py')
CHASSIS, ENGINE = 2, 5


def _merge(a, b):
	if not a:
		return b
	if not b:
		return a
	for key, value in b.items():
		a[key] = _merge(a.get(key), value) if isinstance(value, dict) else value
	return a


def _load():
	text = io.open(SRC, encoding='utf-8').read()
	body = re.search(r'^def _fitting_change_diff\(.*?(?=^def |\Z)', text, re.S | re.M).group(0)
	ns = {'_merge_diff': _merge}
	exec(body, ns)
	return ns['_fitting_change_diff']


class FittingChangeDiffTest(unittest.TestCase):
	def setUp(self):
		self.fn = _load()
		self.depot = {ENGINE: {21: 1}}

	def _count(self, typeIdx, cd):
		return self.depot.get(typeIdx, {}).get(cd)

	def _give_back(self, cd, count):
		typeIdx = CHASSIS if cd < 20 else ENGINE
		bucket = self.depot.setdefault(typeIdx, {})
		bucket[cd] = bucket.get(cd, 0) + count
		return {'inventory': {typeIdx: {cd: bucket[cd]}}}

	def test_two_modules_changed_by_one_install_are_both_named(self):
		# engine 21 (one in the depot) goes on, and a second module changes with it
		diff = self.fn({CHASSIS: 10, ENGINE: 20}, {CHASSIS: 11, ENGINE: 21}, self._count, self._give_back)
		self.assertEqual(diff['inventory'][ENGINE], {20: 1, 21: 1})
		# 11 is not in the depot: it must still be named (None), and the module that
		# came off is back in the depot
		self.assertEqual(diff['inventory'][CHASSIS], {10: 1, 11: None})

	def test_nothing_changed_gives_no_diff(self):
		self.assertEqual(self.fn({ENGINE: 20}, {ENGINE: 20}, self._count, self._give_back), None)
		self.assertEqual(self.depot, {ENGINE: {21: 1}})


if __name__ == '__main__':
	unittest.main()
