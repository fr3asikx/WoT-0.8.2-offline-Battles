# -*- coding: utf-8 -*-
"""Headless smoke run of the bot planner, per difficulty tier and team size.

No game needed:   python tests/sim_bot_planner.py [ticks]
Needs Python 2.7 - the planner is Python 2 code (conda create -n py27 python=2.7).

Two teams of synthetic tanks drive and fight under BotDirectorV2 on a few maps.
The run fails when the planner raises. That is its whole purpose: the easy and
medium branches were locked out in 2.0, and outside the client nothing else
executes them. It says nothing about how well the bots play.
"""
import math
import os
import random
import sys
import traceback
import types

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'offhangar')


def _install_package_shim():
	# gui.mods.offhangar spreads over sub-folders, exactly like the mod's own __init__.py
	for name in ('gui', 'gui.mods', 'gui.mods.offhangar'):
		module = types.ModuleType(name)
		module.__path__ = []
		sys.modules[name] = module
	sys.modules['gui'].mods = sys.modules['gui.mods']
	sys.modules['gui.mods'].offhangar = sys.modules['gui.mods.offhangar']
	sys.modules['gui.mods.offhangar'].__path__ = [ROOT] + [
		os.path.join(ROOT, sub) for sub in ('core', 'native', 'ai', 'combat', 'physics', 'ui', 'network')]


_install_package_shim()
from gui.mods.offhangar import bot_ai_v2, prebaked_navigation  # noqa: E402

CLASSES = ('heavyTank', 'heavyTank', 'mediumTank', 'mediumTank', 'mediumTank',
           'lightTank', 'AT-SPG', 'AT-SPG', 'SPG', 'heavyTank',
           'mediumTank', 'heavyTank', 'lightTank', 'AT-SPG', 'mediumTank')
HP = 1400.0
RELOAD = 9.0
STEP = 0.25


def descriptor(index, class_tag, level=8):
	# the fields bot_ai.build_vehicle_profile and bot_capabilities read off a VehicleDescr
	shot = {'piercingPower': (175.0, 175.0), 'speed': 800.0, 'gravity': 9.81, 'maxDistance': 720.0,
	        'shell': {'kind': 'ARMOR_PIERCING', 'damage': (320.0, 320.0), 'caliber': 100.0}}
	explosive = dict(shot)
	explosive['shell'] = {'kind': 'HIGH_EXPLOSIVE', 'damage': (420.0, 420.0), 'caliber': 100.0}
	return {
		'type': {'name': 'ussr:Sim_%s_%d' % (class_tag, index), 'level': level, 'tags': frozenset([class_tag])},
		'level': level, 'maxHealth': int(HP),
		'hull': {'primaryArmor': (110.0, 80.0, 60.0), 'maxHealth': 1000},
		'turret': {'primaryArmor': (150.0, 100.0, 80.0), 'maxHealth': 400, 'rotationSpeed': 0.5,
		           'yawLimits': None, 'circularVisionRadius': 400.0},
		'gun': {'reloadTime': RELOAD, 'shots': (shot, explosive), 'pitchLimits': (-0.4, 0.12),
		        'rotationSpeed': 0.5, 'aimingTime': 2.5, 'shotDispersionAngle': 0.004, 'turretYawLimits': None},
		'chassis': {'rotationSpeed': 0.6, 'terrainResistance': (1.0, 1.2, 2.0)},
		'physics': {'speedLimits': (11.0, 4.0), 'weight': 40000.0, 'enginePower': 400000.0},
		'engine': {'power': 400000.0},
	}


def run(map_name, tiers, sizes, seed, ticks):
	"""-> (orders, {error text: count}). tiers/sizes are (team 1, team 2)."""
	rnd = random.Random(seed)
	routes = prebaked_navigation.mode_routes(prebaked_navigation.load_graph(map_name), 'ctf')
	bases = {1: (-250.0, -250.0), 2: (250.0, 250.0)}
	director = bot_ai_v2.BotDirectorV2(map_name, 1000 + seed, bases, (-500.0, -500.0, 500.0, 500.0), routes)
	director.set_v2_config(True, None, 1.0)
	bots = {}
	bot_id = 1000
	for team in (1, 2):
		for index, class_tag in enumerate(CLASSES[:sizes[team - 1]]):
			tier = tiers[team - 1]
			if tier == 'mixed':
				tier = rnd.choice(('easy', 'medium', 'hard'))
			position = [bases[team][0] + rnd.uniform(-40, 40), 0.0, bases[team][1] + rnd.uniform(-40, 40)]
			director.register(bot_id, team, descriptor(index, class_tag), 'Bot_%d' % bot_id,
			                  skill_tier=tier, spawn_position=tuple(position))
			# offline_battle.py copies mock._offh_skill['tier'] onto the agent every order tick
			director.agents[bot_id]['skill_tier'] = tier
			bots[bot_id] = {'team': team, 'pos': position, 'yaw': 0.0, 'hp': HP, 'cls': class_tag,
			                'timer': RELOAD, 'tier': tier}
			bot_id += 1
	errors = {}

	def note(label):
		lines = traceback.format_exc().strip().splitlines()
		key = '%s: %s @ %s' % (label, lines[-1], lines[-3].strip() if len(lines) >= 3 else '')
		errors[key] = errors.get(key, 0) + 1

	orders = 0
	now = 100.0
	director._battle_start_at = now
	for _unused in range(ticks):
		now += STEP
		for observer_id in sorted(bots):
			observer = bots[observer_id]
			if observer['hp'] <= 0:
				continue
			for target_id in sorted(bots):
				target = bots[target_id]
				if target['team'] == observer['team']:
					continue
				distance = math.hypot(observer['pos'][0] - target['pos'][0], observer['pos'][2] - target['pos'][2])
				try:
					director.update_contact(observer['team'], target_id, target['team'], tuple(target['pos']),
					                        target['hp'], HP, target['cls'],
					                        distance < 380.0 and target['hp'] > 0, now, 110.0, 5.0)
				except Exception:
					note('update_contact')
		for bot_id in sorted(bots):
			bot = bots[bot_id]
			if bot['hp'] <= 0:
				continue
			bot['timer'] += STEP
			try:
				order = director.order_for(bot_id, tuple(bot['pos']), bot['yaw'], bot['hp'], HP, now,
				                           RELOAD, bot['timer'])
			except Exception:
				note('order_for[%s]' % bot['tier'])
				continue
			orders += 1
			goal = order.get('move_position')
			if goal:
				dx, dz = float(goal[0]) - bot['pos'][0], float(goal[-1]) - bot['pos'][2]
				distance = math.hypot(dx, dz)
				if distance > 1.0:
					step = min(distance, 2.5)
					bot['pos'][0] += dx / distance * step
					bot['pos'][2] += dz / distance * step
					bot['yaw'] = math.atan2(dx, dz)
			target_id = order.get('target_id')
			if target_id in bots and order.get('fire_allowed') and bot['timer'] >= RELOAD and bots[target_id]['hp'] > 0:
				bot['timer'] = 0.0
				bots[target_id]['hp'] -= 320.0
				try:
					director.notify_shot(bot_id, now)
					director.note_damage_received(target_id, bot_id, tuple(bot['pos']), 320.0,
					                              bots[target_id]['yaw'], 0.0, now)
				except Exception:
					note('notify')
	return orders, errors


def main():
	ticks = int(sys.argv[1]) if len(sys.argv) > 1 else 400  # 100 s: the teams meet after about 35 s
	cases = []
	for tiers in (('hard', 'hard'), ('easy', 'easy'), ('medium', 'medium'), ('hard', 'easy'), ('mixed', 'mixed')):
		cases.append(('02_malinovka', tiers, (10, 10)))
	for map_name, sizes in (('04_himmelsdorf', (10, 1)), ('05_prohorovka', (1, 15)),
	                        ('29_el_hallouf', (4, 6)), ('18_cliff', (15, 15))):
		cases.append((map_name, ('mixed', 'easy'), sizes))
	failed = 0
	total_orders = 0
	for map_name, tiers, sizes in cases:
		orders, errors = run(map_name, tiers, sizes, 1, ticks)
		total_orders += orders
		failed += sum(errors.values())
		print('%-18s tiers=%-15s sizes=%-8s orders=%-6d exceptions=%d' % (
			map_name, '/'.join(tiers), '%dv%d' % sizes, orders, sum(errors.values())))
		for text, count in sorted(errors.items(), key=lambda item: -item[1])[:5]:
			print('    %dx %s' % (count, text[:240]))
	print('%d planner orders, %d exceptions' % (total_orders, failed))
	return 1 if failed else 0


if __name__ == '__main__':
	sys.exit(main())
