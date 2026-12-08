"""Unit & regression tests for E7 Gear Advisor data foundation."""

import json
import os
import random
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError, URLError
from unittest.mock import Mock, patch

from src.builder import compile_library, derive_build_from_cluster
from src.account_profile import AccountProfileManager, POOLS, SLOTS, STAGES, build_preset_profile, build_profile_from_gear_txt, role_for_gear, shortage_summary
from src.gs_engine import _sample_completed_rolls, calc_fribbels_gs, evaluate_gear, match_builds, simulate_reforge_gs, validate_gear
from src.hero_library_sync import FRIBBELS_HERODATA_URL, FRIBBELS_ZH_LOCALE_URL, _RequestBudget, sync_live_hero_library
from src.inventory import read_fribbels
from src.schema import validate_built_library, validate_cluster_record
from src.stopping_engine import evaluate_roi_decision, exact_speed_stopping_dp, roi_unavailable_reason
from src.roi_report import estimated_budgets, export_report
from src.updater import DataFoundationUpdater

ROOT = Path(__file__).resolve().parent.parent


class TestEnhancementPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builds = DataFoundationUpdater(ROOT).load_dist()["builds"]

    def test_level_85_heroic_flat_stat_floors_allow_roi(self):
        profile = build_preset_profile("late_pvp", ["RTA"], "balanced", [])
        for stat, minimum in (("Attack", 30), ("Health", 147), ("Defense", 25)):
            with self.subTest(stat=stat):
                slot, main, value = ("Weapon", "Attack", 100) if stat == "Health" else ("Helmet", "Health", 540)
                gear = {"gear": slot, "set": "SpeedSet", "level": 85, "rank": "Heroic", "enhance": 0,
                        "main": {"type": main, "value": value},
                        "substats": [{"type": stat, "value": minimum}, {"type": "Speed", "value": 4},
                                     {"type": "CriticalHitChancePercent", "value": 5}]}
                self.assertTrue(validate_gear(gear)[0])
                self.assertIsNotNone(evaluate_roi_decision(gear, profile))
                gear["substats"][0]["value"] -= 1
                self.assertIsNone(evaluate_roi_decision(gear, profile))
                self.assertIn(f"低于下限 {minimum}", roi_unavailable_reason(gear))

    @staticmethod
    def piece(slot, set_key, stage, main, values, **extras):
        names = ("CriticalHitChancePercent", "CriticalHitDamagePercent", "Speed",
                 "AttackPercent" if slot == "Weapon" else "EffectResistancePercent")
        return {"gear": slot, "set": set_key, "level": 85, "rank": "Epic", "enhance": stage,
                "main": {"type": main[0], "value": main[1]},
                "substats": [{"type": stat, "value": value} for stat, value in zip(names, values)], **extras}

    def test_speed_is_exact_monotone_and_fast(self):
        solve = exact_speed_stopping_dp
        red5, red4, purple4 = (solve(0, speed, rank=rank, lambda_=.3)
                               for speed, rank in ((5, "Epic"), (4, "Epic"), (4, "Heroic")))
        for key in ("p20", "spd_roi"):
            self.assertGreater(red5[key], red4[key])
            self.assertGreater(red4[key], purple4[key])
        self.assertGreater(solve(0, 5, level=88, lambda_=.3)["min_spd_by_stage"][12],
                           red5["min_spd_by_stage"][12])
        # Only the +15 jump can take a +12 Lv88 17-speed piece to its target.
        native = solve(12, 17, 3, level=88)
        self.assertAlmostEqual(native["p20"], .25)
        self.assertAlmostEqual(native["p22"], .25 * .33)
        # A Heroic item with Speed cannot jump it on +9→+12.
        purple = solve(9, 13, 3, rank="Heroic")
        self.assertAlmostEqual(purple["p20"], solve(12, 13, 3, rank="Heroic")["p20"])
        start = perf_counter()
        for _ in range(100):
            self.assertEqual(solve(0, 5, lambda_=.3), red5)
        self.assertLess((perf_counter() - start) / 100, .005)

    def test_speed_shortage_uses_stage_targets_and_rewards_five_speed_epics(self):
        builds = [{"hero_id": f"hero-{n}", "category": "纯输出" if n else "一速",
                   "modes": ["RTA"], "sets": {"set4": ["SpeedSet"]}} for n in range(20)]
        finished = [self.piece("Helmet", "SpeedSet", 15, ("Health", 2700), (15, 14, speed, 8), id=n)
                    for n, speed in enumerate((16, 17, 18, 18, 18, 18, 18), 1)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gear.txt"
            path.write_text(json.dumps({"items": finished}), encoding="utf-8")
            for stage, threshold in zip(STAGES, (16, 18, 20, 20)):
                with self.subTest(stage=stage):
                    profile, _ = build_profile_from_gear_txt(path, builds, ["RTA"], "balanced", stage_preset=stage)
                    self.assertEqual(profile["category_slot_gaps"]["一速|Weapon"]["gatekeeper_gs"], threshold)
                    gap = profile["category_slot_gaps"]["一速|Helmet"]
                    self.assertEqual((gap["supply_at_18_speed"], gap["supply_at_20_speed"]), (5, 0))
                    if threshold != 20:
                        self.assertGreater(gap["gatekeeper_gs"], 18)
                        continue
                    self.assertEqual((gap["gatekeeper_gs"], gap["supply_at_meta"]), (20, 0))
                    self.assertEqual((gap["gap"], gap["gap_mult"]), (gap["demand_k"], 1.30))
                    profile["pool_lambda"][POOLS[0]] = 2.29
                    for level in (85, 88):
                        with self.subTest(level=level):
                            gear = self.piece("Helmet", "AttackSet", 0, ("Health", 500),
                                              (4, 5, 5, 5), level=level)
                            decision = evaluate_roi_decision(gear, profile)
                            self.assertEqual((decision["code"], decision["next_stage"]), ("SPEED_CHECK", 3))
                            self.assertEqual(decision["speed"]["goal_speed"], 20)
                            self.assertGreater(decision["speed"]["spd_roi"], 2.29)
                            gear["substats"][2]["value"] = 4
                            self.assertFalse(evaluate_roi_decision(gear, profile)["speed"]["should_continue"])

    def test_speed_target_rolls_past_full_stock_and_only_the_core_reference_is_capped(self):
        builds = [{"hero_id": f"hero-{n}", "category": "纯输出" if n else "一速",
                   "modes": ["RTA"], "sets": {"set4": ["SpeedSet"]}} for n in range(20)]
        scenarios = (
            ((20, 20, 20, 20), (21, 23)),
            ((24, 23, 21, 21, 19), (22, 24)),
            ((26, 25, 23, 23), (24, 26)),
            ((30, 29, 29, 28), (29, 26)),
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gear.txt"
            for speeds, targets in scenarios:
                with self.subTest(speeds=speeds):
                    finished = [self.piece("Helmet", "SpeedSet", 15, ("Health", 2700), (15, 14, speed, 8),
                                           level=88, id=n) for n, speed in enumerate(speeds, 1)]
                    path.write_text(json.dumps({"items": finished}), encoding="utf-8")
                    profile, _ = build_profile_from_gear_txt(path, builds, ["RTA"], "balanced", stage_preset="endgame_rta")
                    gap = profile["category_slot_gaps"]["一速|Helmet"]
                    self.assertEqual((gap["gatekeeper_gs"], gap["core_gs"]), targets)
                    self.assertEqual(gap["supply_at_20_speed"], 4)
                    self.assertEqual(gap["supply_at_meta"], sum(speed >= targets[0] for speed in speeds))
                    self.assertGreaterEqual(gap["gap_mult"], 1.)
                    profile["pool_lambda"][POOLS[0]] = 2.29
                    if targets[0] >= 29:
                        # A Lv88 +12 piece on 23 speed can reach 26, but not the new replacement line.
                        gear = self.piece("Helmet", "AttackSet", 12, ("Health", 2100),
                                          (4, 5, 23, 5), level=88)
                        speed = evaluate_roi_decision(gear, profile)["speed"]
                        self.assertEqual((speed["p_gate"], speed["p_core"]), (0, 0))
                        continue
                    for level in (85, 88):
                        with self.subTest(level=level):
                            gear = self.piece("Helmet", "AttackSet", 0, ("Health", 500), (4, 5, 5, 5), level=level)
                            decision = evaluate_roi_decision(gear, profile)
                            self.assertEqual((decision["code"], decision["next_stage"]), ("SPEED_CHECK", 3))
                            if targets[0] >= 22:
                                self.assertTrue(decision["speed"]["probe_only"])
                                self.assertIsNone(decision["speed"]["min_speed_next"])

    def test_fractional_backup_sets_keep_their_demand_and_bounded_shortage_multiplier(self):
        common = {"category": "纯输出", "modes": ["RTA"]}
        builds = [{**common, "hero_id": f"hero-{n}", "sets": {"set4": ["SpeedSet"]},
                   "usage_rate": .75} for n in range(60)]
        backups = ("RiposteSet", "WarfareSet", "AttackSet")
        builds += [{**common, "hero_id": f"hero-{n}",
                    "sets": {"set4": list(backups), "set2": ["DefenseSet"]}, "usage_rate": .25} for n in range(4)]
        gear = self.piece("Weapon", "SpeedSet", 15, ("Attack", 500), (10, 14, 12, 14), id="weapon")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gear.txt"
            path.write_text(json.dumps({"items": [gear]}), encoding="utf-8")
            profile, _ = build_profile_from_gear_txt(path, builds, ["RTA"], "balanced")
        gaps = profile["set_slot_gaps"]
        for set_key, expected in zip((*backups, "DefenseSet"), (.20, .20, .20, .31)):
            with self.subTest(set_key=set_key):
                gap = gaps[f"{set_key}|Helmet"]
                self.assertTrue(gap["active"])
                self.assertEqual((gap["demand_k"], gap["supply_at_meta"]), (expected, 0))
                self.assertLessEqual(gap["set_mult"], 1.15)
                self.assertNotEqual(gap["band"], "极缺")
        main = gaps["SpeedSet|Helmet"]
        self.assertGreater(main["demand_k"], 1)
        self.assertEqual((main["supply_at_meta"], main["band"], main["set_mult"]), (0, "极缺", 1.65))

    def test_only_real_primary_set_demand_gets_shortage_priority_and_lower_gate(self):
        common = {"category": "纯输出", "modes": ["RTA"]}
        builds = [{**common, "hero_id": f"hero-{n}", "sets": {"set4": ["SpeedSet"]}, "usage_rate": 1.}
                  for n in range(60)]
        for group, (key, raw_demand) in enumerate((("RiposteSet", .8), ("WarfareSet", 1.10),
                                                   ("AttackSet", 1.199), ("ProtectionSet", 1.20))):
            share = raw_demand / (4 * (55 / 60) * (4 / 6))
            for n in range(group * 4, group * 4 + 4):
                builds[n]["usage_rate"] = 1 - share
                builds.append({**common, "hero_id": f"hero-{n}", "sets": {"set4": [key]}, "usage_rate": share})
        gear = self.piece("Weapon", "SpeedSet", 15, ("Attack", 500), (10, 14, 12, 14), id="weapon")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gear.txt"
            path.write_text(json.dumps({"items": [gear]}), encoding="utf-8")
            profile, _ = build_profile_from_gear_txt(path, builds, ["RTA"], "balanced")
        gaps = profile["set_slot_gaps"]
        primary = gaps["ProtectionSet|Helmet"]
        self.assertEqual((primary["primary"], primary["demand_k"], primary["set_mult"]), (True, 2., 1.65))
        self.assertLess(primary["set_gatekeeper"], 54.)
        profile["category_slot_gaps"]["纯输出|Helmet"]["gatekeeper_gs"] = 60.
        for key, display_k in (("RiposteSet", .8), ("WarfareSet", 1.1), ("AttackSet", 1.2)):
            with self.subTest(key=key):
                gap = gaps[f"{key}|Helmet"]
                self.assertEqual((gap["primary"], gap["demand_k"], gap["set_mult"]), (False, display_k, 1.15))
                candidate = self.piece("Helmet", key, 0, ("Health", 500), (4, 5, 4, 5))
                self.assertEqual(evaluate_roi_decision(candidate, profile)["gatekeeper_gs"], 60.)
        ordered = shortage_summary(profile, 144)
        self.assertTrue(all(entry["primary"] for entry in ordered[:12]))

    def test_flat_right_side_never_enters_stat_route(self):
        profile = build_preset_profile("late_pvp", ["RTA", "GVG"], "balanced", self.builds)
        for pool in POOLS:
            profile["pool_lambda"][pool] = .15
        for slot, main, amount in (("Boots", "Attack", 100), ("Necklace", "Health", 500),
                                   ("Ring", "Defense", 55)):
            gear = self.piece(slot, "SpeedSet", 0, (main, amount), (5, 7, 5, 8))
            gear["substats"][2] = {"type": "AttackPercent", "value": 8}
            with self.subTest(slot=slot), patch("src.stopping_engine.evaluate_stat_stopping") as attr, \
                 patch("src.stopping_engine.exact_speed_stopping_dp") as speed:
                decision = evaluate_roi_decision(gear, profile)
                self.assertEqual(decision["code"], "STOP_SELL")
                self.assertEqual(decision["stat"]["stat_roi"], 0)
                attr.assert_not_called()
                speed.assert_not_called()

        # A purple necklace without a speed line can still unlock speed.
        gear = {**gear, "gear": "Necklace", "rank": "Heroic"}
        gear["substats"] = gear["substats"][:3]
        with patch("src.stopping_engine.evaluate_stat_stopping") as attr, \
             patch("src.stopping_engine.exact_speed_stopping_dp", wraps=exact_speed_stopping_dp) as speed:
            self.assertIsNotNone(evaluate_roi_decision(gear, profile)["speed"])
            self.assertGreater(speed.call_args.kwargs["unlock_chance"], 0)
            attr.assert_not_called()

    def test_fribbels_missing_owner_values_do_not_mark_gear_equipped(self):
        gear = self.piece("Weapon", "SpeedSet", 0, ("Attack", 100), (5, 7, 4, 8))
        invalid_ids = ("undefined", " UNDEFINED ", "0", "", "null", "None", None)
        items = [{**gear, "id": i + 1, "ingameEquippedId": value, "equippedById": "123"}
                 for i, value in enumerate(invalid_ids)]
        items.extend([{**gear, "id": "worn", "ingameEquippedId": " 123 "},
                      {**gear, "id": "legacy", "equippedById": "123"}])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gear.txt"
            path.write_text(json.dumps({"items": items, "heroes": [{"ingameId": 123, "name": "Hero"}]}),
                            encoding="utf-8")
            rows = read_fribbels(path, include_hero_context=True)["items"]
        self.assertTrue(all(not row["equipped"] and row["owner"] == "" for row in rows[:-2]))
        self.assertTrue(all(row["equipped"] and row["owner"] == "Hero" for row in rows[-2:]))

    def test_inventory_size_does_not_dilute_shared_shortages_or_inflate_budget(self):
        build = {"category": "纯输出", "modes": ["RTA", "GVG"]}
        builds = [{**build, "hero_id": f"hero-{n}",
                   "sets": {"set4": ["ProtectionSet" if n < 3 else "SpeedSet"]}} for n in range(70)]
        weapon = self.piece("Weapon", "SpeedSet", 15, ("Attack", 500), (20, 21, 13, 21))
        guard = self.piece("Necklace", "ProtectionSet", 15, ("HealthPercent", 60), (20, 21, 16, 21))
        # Unsupported low-level blanks test budget independence without thousands of redundant solves.
        items = ([{**weapon, "id": n} for n in range(1500)] + [{**guard, "id": "guard"}] +
                 [{**weapon, "id": f"blank-{n}", "enhance": 0, "level": 70} for n in range(1155)])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gear.txt"
            path.write_text(json.dumps({"items": items}), encoding="utf-8")
            profile, _ = build_profile_from_gear_txt(path, builds, ["RTA", "GVG"], "balanced")
        self.assertEqual(profile["meta"]["gear_count"], 2656)
        self.assertGreater(profile["meta"]["target_hero_count"], 55)
        gaps = {(gap["set"], gap["slot"]): gap for gap in shortage_summary(profile, 144)}
        protection = gaps["ProtectionSet", "Necklace"]
        self.assertEqual(protection["supply_at_meta"], 1)
        self.assertGreater(protection["demand_k"], 1)
        self.assertEqual(estimated_budgets(profile), dict(zip(POOLS, (8., 5.))))

    def test_bulk_armor_classification_respects_double_crit(self):
        armor = self.piece("Armor", "SpeedSet", 0, ("Defense", 50), (5, 7, 4, 8))
        armor["substats"][-1]["type"] = "HealthPercent"
        self.assertEqual(role_for_gear(armor), "纯输出")
        armor["substats"][-1]["value"] = 35
        self.assertEqual(role_for_gear(armor), "肉C / 斗士")

    def test_calibration_shortages_and_budget_stop_points(self):
        f = self.piece
        good = f("Ring", "ProtectionSet", 9, ("AttackPercent", 35), (15, 13, 4, 6), id="keep")
        reset = f("Ring", "ProtectionSet", 9, ("AttackPercent", 35), (5, 7, 4, 29), id="reset")
        stop = f("Weapon", "UnitySet", 12, ("Attack", 400), (4, 4, 3, 21), id="stop")
        protection = f("Necklace", "ProtectionSet", 15, ("HealthPercent", 60), (15, 20, 6, 7), id="necklace")
        weapons = [f("Weapon", "SpeedSet", 15, ("Attack", 500), (10, 14, 12, 14), id=n) for n in range(1, 31)]
        builds = [{"hero_id": f"target-{n}", "category": "纯输出", "sets": {"set4": [set_key]}, "modes": ["RTA", "GVG"]}
                  for set_key, indices in (("ProtectionSet", range(8)), ("SpeedSet", range(8, 21))) for n in indices]
        builds[0]["sets"]["set4"] = ["ProtectionSet", "RiposteSet", "PursuitSet"]
        builds.append({"hero_id": "pve-target", "category": "纯输出", "sets": {"set4": ["RageSet"]}, "modes": ["PVE"]})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gear.txt"
            path.write_text(json.dumps({"items": [*weapons, protection, good, reset, stop]}), encoding="utf-8")
            budgets = dict(zip(POOLS, (0., .264)))
            profile, report = build_profile_from_gear_txt(path, builds, ["rta", "gvg"], "balanced", budgets=budgets)
            sets = profile["set_slot_gaps"]
            self.assertGreater(sets["ProtectionSet|Necklace"]["set_mult"], sets["SpeedSet|Weapon"]["set_mult"])
            self.assertLess(sets["ProtectionSet|Necklace"]["set_gatekeeper"], sets["SpeedSet|Weapon"]["set_gatekeeper"])
            self.assertLess(sets["RageSet|Ring"]["set_mult"], 1)
            self.assertGreater(sets["RiposteSet|Ring"]["demand_k"], 0)
            self.assertLessEqual(sets["RiposteSet|Ring"]["set_mult"], .88)
            self.assertNotIn("RiposteSet", {gap["set"] for gap in report["shortages"]})
            pve, _ = build_profile_from_gear_txt(path, builds, ["RTA", "GVG", "PVE"], "balanced")
            self.assertGreater(pve["set_slot_gaps"]["RageSet|Ring"]["set_mult"], 1.35)
            self.assertEqual({row["id"] for row in report["unfinished"]}, {"keep", "reset", "stop"})
            self.assertTrue(all(pool["next_spend"] <= pool["budget"] for pool in report["pools"].values()))
            self.assertIn("keep", {row["id"] for row in report["pools"][POOLS[1]]["waiting"]})
            markdown, _, _ = export_report(report, Path(tmp) / "reports", ("md", "csv", "html"))
            self.assertIn("本轮先停 · 有余量再强化到 +12", markdown.read_text(encoding="utf-8"))
            profile["pool_lambda"][POOLS[1]] = 7.
            decisions = [evaluate_roi_decision(g, profile) for g in (good, stop, reset)]
            self.assertEqual([d["code"] for d in decisions], ["CONTINUE", "STOP_SELL", "LOCK_RESET"])
            self.assertEqual([d["headline"] for d in decisions], ["强化到 +12", "停手", "锁定"])
            self.assertGreater(decisions[0]["p_gate"], .8)
            self.assertEqual(decisions[1]["next_cost"], .483)
            self.assertTrue(decisions[2]["scarce"])
            manager = AccountProfileManager(tmp)
            manager.save(profile)
            self.assertEqual(manager.load(), profile)

    def test_legacy_scoring_and_preset_progression(self):
        profiles = [build_preset_profile(stage, ["RTA", "GVG"], "balanced", self.builds) for stage in STAGES]
        for old, new in zip(profiles, profiles[1:]):
            self.assertLess(old["category_slot_gaps"]["纯输出|Weapon"]["gatekeeper_gs"],
                            new["category_slot_gaps"]["纯输出|Weapon"]["gatekeeper_gs"])
            self.assertTrue(all(old["pool_lambda"][pool] < new["pool_lambda"][pool] for pool in POOLS))
        self.assertEqual(len(profiles[0]["category_slot_gaps"]), 7 * len(SLOTS))
        self.assertEqual(len(profiles[0]["set_slot_gaps"]), 24 * len(SLOTS))
        gear = self.piece("Weapon", "SpeedSet", 0, ("Attack", 100), (5, 7, 5, 8))
        legacy = evaluate_gear(gear, [], recorded=True)
        self.assertEqual(legacy, evaluate_gear(gear, [], profile=None, recorded=True))
        enriched = evaluate_gear(gear, [], profile=profiles[0], recorded=True)
        self.assertIn("roi_decision", enriched)
        self.assertEqual({k: v for k, v in enriched.items() if k not in ("roi_decision", "action")},
                         {k: v for k, v in legacy.items() if k != "action"})
        self.assertEqual(role_for_gear(gear), "纯输出")
        bulk = {**gear, "substats": [{"type": "HealthPercent", "value": 8},
                                     {"type": "DefensePercent", "value": 8}]}
        self.assertEqual(role_for_gear(bulk), "纯肉坦克")


class TestDataFoundation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.updater = DataFoundationUpdater(ROOT)
        cls.lib = cls.updater.load_dist()

    def test_library_schema_valid(self):
        ok, errs = validate_built_library(self.lib)
        self.assertTrue(ok, f"Library schema errors: {errs[:5]}")
        self.assertGreaterEqual(self.lib["hero_count"], 100)
        self.assertGreaterEqual(self.lib["build_count"], 120)

    def test_fribbels_gs_precision(self):
        subs = [
            {"type": "Speed", "value": 4},
            {"type": "CriticalHitChancePercent", "value": 5},
            {"type": "CriticalHitDamagePercent", "value": 7},
            {"type": "AttackPercent", "value": 8},
        ]
        # 4*2 + 5*1.6 + 7*(8/7) + 8*1 = 8 + 8 + 8 + 8 = 32.0
        self.assertAlmostEqual(calc_fribbels_gs(subs), 32.0, places=4)
        self.assertAlmostEqual(calc_fribbels_gs([
            {"type": "Attack", "value": 39}, {"type": "Defense", "value": 31},
            {"type": "Health", "value": 174},
        ]), 3.46 + 4.99 + 3.09, places=4)

    def test_incomplete_gear_returns_error_grade(self):
        gear = {"rank": "Epic", "level": 85, "enhance": 0,
                "substats": [{"type": "Speed", "value": 4}]}
        result = evaluate_gear(gear, self.lib["builds"])
        self.assertFalse(result["valid"])
        self.assertEqual(result["grade"], "!")
        self.assertIn("应有 4 条", result["errors"][0])
        self.assertIsNone(result.get("monte_carlo"))

    def test_gear_grade_survives_missing_hero_matches_and_speed_has_separate_advice(self):
        weapon = {"rank": "Epic", "level": 85, "enhance": 0, "gear": "Weapon", "set": "SpeedSet",
                  "main": {"type": "Attack", "value": 100}, "substats": [
            {"type": "Speed", "value": 4}, {"type": "CriticalHitChancePercent", "value": 5},
            {"type": "CriticalHitDamagePercent", "value": 7}, {"type": "AttackPercent", "value": 8},
        ]}
        supported = evaluate_gear(weapon, self.lib["builds"])
        missing = evaluate_gear(weapon, [])
        self.assertEqual((supported["grade"], missing["grade"]), ("S", "S"))
        self.assertIn("保留待复核", missing["action"])
        self.assertEqual(missing["recommendations"], [])
        low_rolls = [{**stat, "value": value} for stat, value in zip(weapon["substats"], (4, 3, 4, 4))]
        for tier in ("relaxed", "standard", "strict"):
            with self.subTest(tier=tier):
                low = evaluate_gear({**weapon, "substats": low_rolls}, [], tier=tier)
                self.assertTrue(low["speed_candidate"])
                self.assertIn(low["grade"], ("A", "B", "C"))
                self.assertIn("先试 +3", low["action"])

    def test_main_attribute_validation_and_plus15_reforge_forecast(self):
        gear = {"rank": "Epic", "level": 85, "enhance": 15, "gear": "Weapon", "set": "SpeedSet",
                "main": {"type": "Attack", "value": 500}, "substats": [
            {"type": "Speed", "value": 12}, {"type": "CriticalHitChancePercent", "value": 10},
            {"type": "CriticalHitDamagePercent", "value": 7}, {"type": "AttackPercent", "value": 12},
        ]}
        valid = evaluate_gear(gear, [])
        self.assertTrue(valid["valid"], valid)
        self.assertEqual(valid["fribbels_gs"], 60.0)
        self.assertEqual(valid["forecast_stage"], "reforge")
        self.assertGreater(valid["reforge_gain_gs"], 0)
        self.assertEqual(round(valid["monte_carlo"]["median_gs"] - 60, 1), valid["reforge_gain_gs"])
        self.assertIsNone(evaluate_gear({**gear, "reforgeable": False}, [])["monte_carlo"])
        for value in (0, 1, 1220):
            invalid = evaluate_gear({**gear, "main": {"type": "Attack", "value": value}}, [])
            self.assertEqual(invalid["grade"], "!")
            self.assertTrue(any("主属性" in err for err in invalid["errors"]))
        wrong_type = evaluate_gear({**gear, "main": {"type": "Defense", "value": 300}}, [])
        self.assertTrue(any("部位不符" in err for err in wrong_type["errors"]))
        self.assertTrue(evaluate_gear({**gear, "main": {"type": "Attack"}}, [])["valid"])

    def test_build_deduces_known_set_bonuses_and_speed_main(self):
        base = {"atk": 1000, "def": 600, "hp": 6000, "spd": 100, "cr": 15, "cd": 150, "eff": 0, "er": 0}
        record = {"hero_id": "test", "hero_name": "Test", "base": base, "set2": ["HealthSet"]}
        med = {**base, "atk": 525 + 1450, "def": 910, "hp": 8835, "spd": 175, "cd": 210}
        attack = derive_build_from_cluster({**record, "median": med, "set4": ["AttackSet"]})
        self.assertEqual(attack["sub_weights"]["AttackPercent"], 0)
        destruction = derive_build_from_cluster({**record, "median": med, "set4": ["DestructionSet"]})
        self.assertEqual(destruction["sub_weights"]["CriticalHitDamagePercent"], 0)
        speed = derive_build_from_cluster({**record, "median": med, "set4": ["SpeedSet"]})
        self.assertEqual(speed["est_sub_speed"], 5)
        self.assertEqual(speed["sub_weights"]["Speed"], 0)
        self.assertIn("Speed", speed["main_stats"]["Boots"])

    def test_plus12_reforge_starts_with_four_completed_rolls(self):
        gear = {"rank": "Epic", "enhance": 12, "substats": [
            {"type": "Speed", "value": 8}, {"type": "AttackPercent", "value": 8},
            {"type": "CriticalHitChancePercent", "value": 5},
            {"type": "CriticalHitDamagePercent", "value": 7},
        ]}
        valid, errors, enriched = validate_gear(gear)
        self.assertTrue(valid, errors)
        self.assertEqual(sum(s["min_rolls"] for s in enriched), 1)
        for seed in range(20):
            rolls = _sample_completed_rolls(enriched, 4, random.Random(seed))
            self.assertEqual(sum(rolls), 4)
            self.assertTrue(all(s["min_rolls"] <= r <= s["max_rolls"] for s, r in zip(enriched, rolls)))
        rng = Mock()
        rng.choice.side_effect = lambda options: options[0]
        rng.randrange.return_value = 1
        with patch("src.gs_engine.random.Random", return_value=rng):
            result = simulate_reforge_gs(enriched, "Epic", 12, trials=1)
        self.assertEqual(result["median_gs"], 56.7)

    def test_modified_roll_fallback_stays_within_limits(self):
        gear = {"rank": "Epic", "enhance": 12, "modified": True,
                "substats": [{"type": name, "value": 4} for name in
                             ("Speed", "AttackPercent", "HealthPercent", "EffectivenessPercent")]}
        valid, errors, enriched = validate_gear(gear)
        self.assertTrue(valid, errors)
        self.assertEqual(_sample_completed_rolls(enriched, 4, random.Random(0)), [1, 0, 0, 0])
        self.assertIsNotNone(simulate_reforge_gs(enriched, "Epic", 12, trials=5))

    def test_heroic_unlocks_before_plus15_and_can_roll_the_new_stat(self):
        gear = {"rank": "Heroic", "substats": [
            {"type": "AttackPercent", "value": 8},
            {"type": "HealthPercent", "value": 8},
            {"type": "CriticalHitChancePercent", "value": 5},
        ]}
        valid, errors, enriched = validate_gear(gear)
        self.assertTrue(valid, errors)
        rng = Mock()
        rng.randrange.side_effect = [0, 0, 0, 3]
        candidate_pools = []

        def choose(options):
            if isinstance(options[0], str):
                candidate_pools.append(options)
                return "Speed"
            return max(options)

        rng.choice.side_effect = choose
        with patch("src.gs_engine.random.Random", return_value=rng):
            result = simulate_reforge_gs(enriched, "Heroic", 0, {"Speed": 1}, trials=1,
                                         slot="Boots", main_type="DefensePercent")
        self.assertEqual([call.args[0] for call in rng.randrange.call_args_list], [3, 3, 3, 4])
        self.assertNotIn("DefensePercent", candidate_pools[0])
        self.assertNotIn("AttackPercent", candidate_pools[0])
        self.assertEqual(result["median_eff_gs"], 18.0)  # (4 initial + 4 at +15 + 1 reforge) * 2
        self.assertEqual(result["median_gs"], 73.6)

    def test_provenance_distinguishes_all_three_sources_in_recommendations(self):
        record = {
            "hero_id": "support", "hero_name": "Support", "set4": ["SpeedSet"], "set2": ["HitSet"],
            "base": {"atk": 1000, "def": 600, "hp": 6000, "spd": 105, "cr": 15, "cd": 150, "eff": 0, "er": 0},
            "median": {"atk": 1500, "def": 1800, "hp": 24000, "spd": 200, "cr": 15, "cd": 150, "eff": 200, "er": 200},
        }
        live = {**record, "hero_id": "live", "data_source": "fribbels_live",
                "sample_size": 1284, "synced_at": "2026-12-04T00:00:00Z"}
        lib = compile_library([record, live], [{**record, "hero_id": "custom"}])
        self.assertEqual([lib[k] for k in ("live_build_count", "preset_build_count", "custom_build_count")], [1, 1, 1])
        gear = {"gear": "Helmet", "set": "SpeedSet", "substats": [
            {"type": "HealthPercent", "value": 8}, {"type": "DefensePercent", "value": 8},
            {"type": "EffectivenessPercent", "value": 8}, {"type": "EffectResistancePercent", "value": 8},
        ]}
        ok, errors, subs = validate_gear(gear)
        self.assertTrue(ok, errors)
        matches = {m["data_source"]: m for m in match_builds(gear, subs, lib["builds"])}
        self.assertEqual(matches["fribbels_live"]["sample_size"], 1284)
        self.assertEqual(matches["fribbels_live"]["synced_at"], live["synced_at"])
        for source in ("seed_preset", "custom"):
            self.assertEqual(matches[source]["sample_size"], 0)
            self.assertIsNone(matches[source]["synced_at"])
        self.assertTrue(validate_cluster_record({**live, "sample_size": 0}))
        self.assertTrue(validate_cluster_record({**live, "data_source": "unknown"}))
        self.assertTrue(validate_cluster_record({**live, "sample_size": True}))

    def test_online_sync_refreshes_hero_catalog_and_falls_back_to_cache(self):
        old = {"rarity": 5, "calculatedStatus": {"lv60SixStarFullyAwakened": {"atk": 900}}}
        buffed = {"rarity": 5, "calculatedStatus": {"lv60SixStarFullyAwakened": {"atk": 1100}}}
        rows = [{"sets": {"set_speed": 4}, "atk": 1500, "spd": 220}] * 18
        response = {
            FRIBBELS_HERODATA_URL: {"Old Hero": buffed, "New Hero": buffed},
            FRIBBELS_ZH_LOCALE_URL: {"heroes": {"New Hero": "新英雄"}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp)
            (raw / "herodata.json").write_text(json.dumps({"Old Hero": old}), encoding="utf-8")
            (raw / "zh_hero_names.json").write_text('{"Old Hero": "Old name"}', encoding="utf-8")
            with patch("src.hero_library_sync.fetch_hero_builds_raw", return_value=(rows, "live")):
                with patch("src.hero_library_sync._http_get_json", side_effect=lambda url, **_: response[url]) as fetch:
                    clusters, stats = sync_live_hero_library(raw, request_delay=0)
                self.assertEqual({call.args[0] for call in fetch.call_args_list}, set(response))
                self.assertFalse(stats["herodata_fallback"])
                self.assertEqual({c["hero_id"] for c in clusters}, {"old_hero", "new_hero"})
                self.assertEqual({c["base"]["atk"] for c in clusters}, {1100})
                self.assertTrue(all(c["data_source"] == "fribbels_live" and c["sample_size"] == 18
                                    and c["synced_at"] for c in clusters))
                with patch("src.hero_library_sync._http_get_json", side_effect=URLError("offline")):
                    fallback, stats = sync_live_hero_library(raw, only_heroes=["New Hero"], request_delay=0)
                self.assertTrue(stats["herodata_fallback"])
                self.assertTrue(stats["zh_names_fallback"])
                self.assertEqual(fallback[0]["hero_name"], "新英雄")

    def test_localized_hero_names_repair_existing_builds_and_apply_during_sync(self):
        base = {"atk": 1000, "def": 650, "hp": 6000, "spd": 108, "cr": 15, "cd": 150, "eff": 0, "er": 0}
        first = {"hero_id": "baal_and_sezan", "hero_name": "Baal & Sezan", "aliases": ["Baal & Sezan"],
                 "set4": ["SpeedSet"], "set2": ["HealthSet"], "base": base, "median": base,
                 "data_source": "fribbels_live", "sample_size": 50, "synced_at": "2026-01-01T00:00:00Z"}
        second = {**first, "hero_id": "aubade_ludwig", "hero_name": "Aubade Ludwig", "aliases": ["Aubade Ludwig"]}
        catalog = {"Baal & Sezan": {"rarity": 5, "calculatedStatus": {"lv60SixStarFullyAwakened": {"atk": 1000}}}}
        rows = [{"sets": {"set_speed": 4}, "atk": 1800, "spd": 220}] * 18
        with tempfile.TemporaryDirectory() as tmp:
            updater = DataFoundationUpdater(Path(tmp))
            updater.import_clusters([first, second], mode="replace")
            updater.upsert_custom_build({**second, "hero_name": "My Custom Name", "build_id": "custom_anchor"})
            (updater.raw_dir / "hero_names_zh.json").write_text(json.dumps({
                "Aubade Ludwig": {"zh": "黎明序曲鲁特比", "aliases": ["光鲁特比"]},
            }, ensure_ascii=False), encoding="utf-8")
            updater.rebuild()
            seed = json.loads(updater.seed_path.read_text(encoding="utf-8"))["clusters"]
            self.assertEqual(seed[1], {**second, "hero_name": "黎明序曲鲁特比", "aliases": ["Aubade Ludwig", "光鲁特比"]})
            self.assertEqual(updater.list_custom_builds()[0]["hero_name"], "My Custom Name")

            (updater.raw_dir / "herodata.json").write_text(json.dumps(catalog), encoding="utf-8")
            progress = Mock()
            with patch("src.hero_library_sync._http_get_json", return_value={"Baal ＆ Sezan": "巴尔&塞尚", "placeholder": "English"}) as locale, \
                 patch("src.hero_library_sync.fetch_hero_builds_raw", return_value=(rows, "live")) as fetch:
                updater.sync_hero_library(only_heroes=["baal & sezan"], adaptive=True, progress_callback=progress)
            self.assertEqual(locale.call_args.args[0], FRIBBELS_ZH_LOCALE_URL)
            self.assertEqual(fetch.call_args.args[0], "Baal & Sezan")
            self.assertTrue(any(call.args[2:4] == ("巴尔&塞尚", "live") for call in progress.call_args_list))
            build = next(rec for rec in updater.load_dist()["builds"] if rec["hero_id"] == "baal_and_sezan")
            self.assertEqual((build["hero_name"], build["aliases"]), ("巴尔&塞尚", ["Baal & Sezan"]))
            cache = json.loads((updater.raw_dir / "zh_hero_names.json").read_text(encoding="utf-8"))
            self.assertEqual(cache, {"Baal ＆ Sezan": "巴尔&塞尚"})

    def test_interactive_sync_budget_starts_quickly_then_limits_rolling_requests(self):
        budget = _RequestBudget()
        now = [0.0]

        def advance(delay):
            now[0] += delay

        with patch("src.hero_library_sync.time.monotonic", side_effect=lambda: now[0]), \
             patch("src.hero_library_sync.time.sleep", side_effect=advance):
            times = []
            for _ in range(11):
                self.assertTrue(budget.acquire())
                times.append(now[0])
            self.assertEqual(times, [0, 0, 20, 20, 40, 40, 60, 60, 80, 80, 300])
            budget.defer("rate_limited", 360)
            cancel = Mock()
            cancel.is_set.return_value = False
            cancel.wait.return_value = True
            notify = Mock()
            self.assertFalse(budget.acquire(cancel_event=cancel, on_wait=notify))
            notify.assert_called_once_with("rate_limited", 360)

    def test_interactive_sync_retries_rate_error_then_saves_success_and_leaves_queue(self):
        info = {"rarity": 5, "calculatedStatus": {"lv60SixStarFullyAwakened": {"atk": 1000}}}
        catalog = dict.fromkeys(("Covered", "First", "Second", "Third"), info)
        rows = [{"sets": {"set_speed": 4}, "atk": 2000, "spd": 240}] * 18
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps({"data": rows}).encode("utf-8")
        budget = Mock()
        rate_limit = HTTPError("https://example.invalid", 429, "Rate limit", {"Retry-After": "360"}, None)
        refused = HTTPError("https://example.invalid", 403, "Forbidden", {}, None)
        with tempfile.TemporaryDirectory() as tmp, \
             patch("src.hero_library_sync.fetch_herodata", return_value=catalog), \
             patch("src.hero_library_sync.fetch_zh_hero_names", return_value={}), \
             patch("src.hero_library_sync._APP_REQUEST_BUDGET", budget), \
             patch("src.hero_library_sync.urllib.request.urlopen", side_effect=[response, rate_limit, refused]) as fetch:
            raw = Path(tmp)
            clusters, stats = sync_live_hero_library(raw, adaptive=True, covered_hero_ids={"covered"})
            self.assertTrue((raw / "hero_library_cache" / "first.json").is_file())
            self.assertFalse((raw / "hero_library_cache" / "second.json").exists())
        self.assertEqual([call.args[0].data for call in fetch.call_args_list], [b"First", b"Second", b"Second"])
        self.assertEqual([x.args for x in budget.defer.call_args_list], [("rate_limited", 360), ("rate_limited", 300)])
        self.assertEqual([rec["hero_id"] for rec in clusters], ["first"])
        self.assertEqual((stats["skipped_covered"], stats["processed"], stats["pending"], stats["retries"]), (1, 1, 2, 1))
        self.assertTrue(stats["paused"])

    def test_interactive_refresh_preserves_unrepresented_presets_and_partial_runs(self):
        panel = {"atk": 1000, "def": 650, "hp": 6500, "spd": 108, "cr": 15, "cd": 150, "eff": 0, "er": 0}
        base = {"hero_id": "first", "hero_name": "First", "base": panel, "median": panel,
                "set4": ["SpeedSet"], "set2": ["HealthSet"]}
        live = {**base, "data_source": "fribbels_live", "sample_size": 50}
        fresh = {**live, "sample_size": 60}
        untouched = {**base, "hero_id": "other", "hero_name": "Other"}
        with tempfile.TemporaryDirectory() as tmp:
            updater = DataFoundationUpdater(Path(tmp))
            updater.import_clusters([base, live, untouched], mode="replace")
            with patch("src.updater.sync_live_hero_library", return_value=([fresh], {"paused": True})):
                updater.sync_hero_library(adaptive=True)
            lib = updater.load_dist()
            self.assertEqual((lib["live_build_count"], lib["preset_build_count"]), (1, 2))
            self.assertEqual([b["sample_size"] for b in lib["builds"] if b["data_source"] == "fribbels_live"], [60])
            with patch("src.updater.sync_live_hero_library", return_value=([], {"cancelled": True})):
                result = updater.sync_hero_library(adaptive=True)
            self.assertFalse(result["published"])
            self.assertEqual(updater.load_dist(), lib)

    def test_incremental_sync_skips_recent_publications_and_saves_cache_before_network(self):
        now = datetime.now(timezone.utc)
        catalog = dict.fromkeys(("Fresh", "Cached", "Stale", "Newer Cache"),
                                {"rarity": 5, "calculatedStatus": {"lv60SixStarFullyAwakened": {"atk": 1000}}})
        panel = {"atk": 1000, "def": 650, "hp": 6000, "spd": 108, "cr": 15, "cd": 150, "eff": 0, "er": 0}
        now_rows = [{"sets": {"set_speed": 4}, "atk": 2000, "spd": 240}] * 18

        def record(name, days_old):
            return {"hero_id": name.lower().replace(" ", "_"), "hero_name": name,
                    "set4": ["SpeedSet"], "set2": ["HealthSet"], "base": panel, "median": panel,
                    "data_source": "fribbels_live", "sample_size": 50,
                    "synced_at": (now - timedelta(days=days_old)).isoformat()}

        with tempfile.TemporaryDirectory() as tmp:
            updater = DataFoundationUpdater(Path(tmp))
            updater.import_clusters([record("Fresh", 2), record("Stale", 31), record("Newer Cache", 2)], mode="replace")
            (updater.raw_dir / "herodata.json").write_text(json.dumps(catalog), encoding="utf-8")
            cache = updater.raw_dir / "hero_library_cache"
            cache.mkdir()
            for slug, age in (("cached", 14), ("newer_cache", 1)):
                path = cache / f"{slug}.json"
                path.write_text(json.dumps(now_rows), encoding="utf-8")
                ts = (now - timedelta(days=age)).timestamp()
                os.utime(path, (ts, ts))

            def online(name, **_):
                self.assertEqual(name, "Stale")
                published = {b["hero_id"]: b for b in updater.load_dist()["builds"]}
                self.assertEqual(published["cached"]["sample_size"], 18)
                self.assertEqual(published["newer_cache"]["sample_size"], 18)
                self.assertEqual(published["fresh"]["sample_size"], 50)
                return now_rows, "live"

            progress = Mock()
            with patch("src.hero_library_sync.fetch_hero_builds_raw", side_effect=online) as fetch:
                stats = updater.sync_hero_library(incremental=True, refresh_herodata=False, progress_callback=progress)
                fetch.assert_called_once()
            self.assertEqual((stats["skipped_covered"], stats["from_cache"], stats["from_live"]), (1, 2, 1))
            self.assertEqual((stats["cached_clusters_published"], stats["clusters_created"]), (2, 3))
            self.assertEqual(progress.call_args_list[0].args, (0, 3, "2", "plan", 1))
            with patch("src.hero_library_sync.fetch_hero_builds_raw") as fetch:
                again = updater.sync_hero_library(incremental=True, refresh_herodata=False)
            fetch.assert_not_called()
            self.assertEqual(again["skipped_covered"], 4)
            self.assertFalse(again["published"])

    def test_reject_impossible_plus9_speed_20(self):
        gear = {
            "rank": "Epic", "level": 85, "enhance": 9, "gear": "Helmet", "set": "SpeedSet",
            "main": {"type": "Health", "value": 1620},
            "substats": [
                {"type": "Speed", "value": 20},
                {"type": "AttackPercent", "value": 8},
                {"type": "CriticalHitChancePercent", "value": 5},
                {"type": "CriticalHitDamagePercent", "value": 7},
            ],
        }
        ok, errs, _ = validate_gear(gear)
        self.assertFalse(ok)
        self.assertTrue(any("上限" in e for e in errs))

    def test_reject_cross_substat_roll_budget_conflict(self):
        gear = {
            "rank": "Epic", "level": 85, "enhance": 9, "gear": "Helmet", "set": "SpeedSet",
            "main": {"type": "Health", "value": 1620},
            "substats": [
                {"type": "Speed", "value": 12},
                {"type": "CriticalHitChancePercent", "value": 15},
                {"type": "AttackPercent", "value": 8},
                {"type": "CriticalHitDamagePercent", "value": 7},
            ],
        }
        ok, errs, _ = validate_gear(gear)
        self.assertFalse(ok)
        self.assertTrue(any("跨词条" in e for e in errs))

    def test_reject_weapon_defense_substat(self):
        gear = {
            "rank": "Epic", "level": 85, "enhance": 0, "gear": "Weapon", "set": "SpeedSet",
            "main": {"type": "Attack", "value": 100},
            "substats": [
                {"type": "DefensePercent", "value": 8},
                {"type": "Speed", "value": 4},
                {"type": "AttackPercent", "value": 8},
                {"type": "CriticalHitChancePercent", "value": 5},
            ],
        }
        ok, errs, _ = validate_gear(gear)
        self.assertFalse(ok)

    def test_evaluate_real_specialized_gear(self):
        # High-ER CritDmg Lifesteal Necklace (no crit chance, no speed) -> should match MA Ken / similar
        gear = {
            "rank": "Epic", "level": 85, "enhance": 0, "gear": "Necklace", "set": "LifestealSet",
            "main": {"type": "CriticalHitDamagePercent", "value": 13},
            "substats": [
                {"type": "EffectResistancePercent", "value": 8},
                {"type": "AttackPercent", "value": 8},
                {"type": "HealthPercent", "value": 7},
                {"type": "DefensePercent", "value": 6},
            ],
        }
        res = evaluate_gear(gear, self.lib["builds"])
        self.assertTrue(res["valid"])
        self.assertEqual(res["fribbels_gs"], 29.0)
        self.assertIsNotNone(res["monte_carlo"])
        self.assertGreater(len(res["recommendations"]), 0)

    def test_custom_build_upsert_and_delete(self):
        custom_rec = {
            "build_id": "custom_test_smoke_unit",
            "hero_id": "test_smoke_hero",
            "hero_name": "测试自定义角色",
            "aliases": ["TestSmoke"],
            "usage_rate": 1.0,
            "meta_weight": 1.0,
            "set4": ["CounterSet"],
            "set2": ["ImmunitySet"],
            "base": {"atk": 1000, "def": 600, "hp": 6000, "spd": 105, "cr": 15, "cd": 150, "eff": 0, "er": 0},
            "median": {"atk": 3500, "def": 1500, "hp": 18000, "spd": 150, "cr": 100, "cd": 270, "eff": 0, "er": 0},
        }
        with tempfile.TemporaryDirectory() as tmp:
            updater = DataFoundationUpdater(Path(tmp))
            shutil.copy2(self.updater.seed_path, updater.seed_path)
            original = updater.rebuild()
            lib_after_add = updater.upsert_custom_build(custom_rec)
            self.assertEqual(lib_after_add["build_count"], original["build_count"] + 1)
            backup = updater.list_backups()[0]
            self.assertEqual(updater.rollback(backup), original)
            self.assertEqual(updater.list_custom_builds(), [])
            self.assertEqual(updater.rebuild()["build_count"], original["build_count"])
            updater.upsert_custom_build(custom_rec)
            deleted, lib_after_del = updater.delete_custom_build("custom_test_smoke_unit")
            self.assertTrue(deleted)
            self.assertEqual(lib_after_del["build_count"], original["build_count"])

    def test_legacy_backup_can_restore_compiled_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            updater = DataFoundationUpdater(Path(tmp))
            legacy = "hero_builds_20260101_000000.json"
            shutil.copy2(self.updater.dist_path, updater.backup_dir / legacy)
            self.assertEqual(updater.list_backups(), [legacy])
            updater.dist_path.write_text("{", encoding="utf-8")
            self.assertEqual(updater.rollback(legacy), self.lib)

    def test_snapshot_restores_seed_clusters_before_rebuild(self):
        original_seed = json.loads(self.updater.seed_path.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            updater = DataFoundationUpdater(Path(tmp))
            shutil.copy2(self.updater.seed_path, updater.seed_path)
            original = updater.rebuild()
            changed = updater.import_clusters(original_seed["clusters"][:1], mode="replace")
            self.assertEqual(changed["build_count"], 1)
            self.assertEqual(updater.rollback(), original)
            restored_seed = json.loads(updater.seed_path.read_text(encoding="utf-8"))
            self.assertEqual(restored_seed, original_seed)
            self.assertEqual(updater.rebuild()["builds"], original["builds"])


if __name__ == "__main__":
    unittest.main()
