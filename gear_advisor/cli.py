#!/usr/bin/env python3
"""CLI entrypoint for managing, updating, and querying the E7 Gear Advisor data foundation."""

import argparse
import json
from pathlib import Path
from src.account_profile import AccountProfileManager, GOALS, POOLS, SLOT_NAMES, build_profile_from_gear_txt
from src.api_server import run_server
from src.gs_engine import evaluate_gear
from src.roi_report import export_report, report_lines
from src.schema import VALID_SETS, validate_built_library
from src.updater import DataFoundationUpdater

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description="E7 Gear Advisor 数据底座 CLI & 更新工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_reb = sub.add_parser("rebuild", help="重新编译 dist/hero_builds.json")
    p_reb.add_argument("--version", default=None, help="自定义版本号")

    p_imp = sub.add_parser("import-clusters", help="从 JSON 文件导入/合并新的英雄流派聚类数据")
    p_imp.add_argument("file", help="包含 clusters 列表的 JSON 文件路径")
    p_imp.add_argument("--mode", choices=["merge", "replace"], default="merge")

    p_sync = sub.add_parser("sync-fribbels", help="同步 Fribbels herodata.json 英雄 Lv60 白值")
    p_sync.add_argument("--local", default=None, help="本地 herodata.json 路径（省略则在线拉取）")

    p_hl = sub.add_parser("sync-hero-library", help="直接从 Fribbels Hero Library 拉取真实全服高分样本并自动聚类更新")
    p_hl.add_argument("--heroes", nargs="*", default=None, help="仅拉取指定英文英雄名（省略则拉取全部 5★ + 热门 3-4★）")
    p_hl.add_argument("--workers", type=int, default=1, help="并发线程数（默认 1，避免触发 AWS 接口限流）")
    p_hl.add_argument("--mode", choices=["replace", "merge"], default="merge")

    p_cust = sub.add_parser("add-custom", help="添加或更新一条用户自定义流派（JSON 文件）")
    p_cust.add_argument("file", help="单条流派 JSON 文件路径")

    p_del = sub.add_parser("del-custom", help="删除一条用户自定义流派")
    p_del.add_argument("build_id", help="要删除的 build_id")

    p_rb = sub.add_parser("rollback", help="回滚到历史备份版本")
    p_rb.add_argument("--backup", default=None, help="指定备份文件名（默认回滚到最近一次）")

    sub.add_parser("validate", help="校验当前 dist/hero_builds.json 完整性")

    p_eval = sub.add_parser("evaluate", help="用当前数据底座评估一件装备（JSON 文件）")
    p_eval.add_argument("file", help="单件装备 JSON 文件路径")
    p_eval.add_argument("--tier", choices=["relaxed", "standard", "strict"], default="standard")

    p_profile = sub.add_parser("calibrate-profile", help="导入 Fribbels gear.txt，校准并保存强化画像")
    p_profile.add_argument("file")
    p_profile.add_argument("--modes", default="rta,gvg", help="玩法，以逗号分隔")
    p_profile.add_argument("--goal", choices=GOALS, default="balanced")

    p_audit = sub.add_parser("audit-budget", help="按装备石、饰品石预算生成强化清单")
    p_audit.add_argument("file")
    p_audit.add_argument("--equip-charms", required=True, type=float, help="装备石，+0→+15 等价份")
    p_audit.add_argument("--acc-charms", required=True, type=float, help="饰品石，+0→+15 等价份")
    p_audit.add_argument("--output", type=Path, help="报告输出目录；缺省只打印")
    p_audit.add_argument("--format", choices=("md", "csv"), action="append", help="可重复；默认 Markdown 与 CSV")

    p_srv = sub.add_parser("serve", help="启动本地 HTTP 更新与评估 API 服务")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)

    args = parser.parse_args()
    updater = DataFoundationUpdater(ROOT)

    if args.cmd == "rebuild":
        lib = updater.rebuild(version_tag=args.version)
        print(f"已编译完成: version={lib['version']}, heroes={lib['hero_count']}, builds={lib['build_count']}")
    elif args.cmd == "import-clusters":
        doc = json.loads(Path(args.file).read_text(encoding="utf-8"))
        clusters = doc.get("clusters", doc if isinstance(doc, list) else [])
        lib = updater.import_clusters(clusters, mode=args.mode)
        print(f"导入成功 ({args.mode}): heroes={lib['hero_count']}, builds={lib['build_count']}")
    elif args.cmd == "sync-fribbels":
        res = updater.sync_fribbels_base_stats(local_herodata_path=args.local)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "sync-hero-library":
        res = updater.sync_hero_library(only_heroes=args.heroes, max_workers=args.workers, mode=args.mode)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "add-custom":
        rec = json.loads(Path(args.file).read_text(encoding="utf-8"))
        lib = updater.upsert_custom_build(rec)
        print(f"自定义流派已写入: builds={lib['build_count']}")
    elif args.cmd == "del-custom":
        ok, lib = updater.delete_custom_build(args.build_id)
        print(f"删除{'成功' if ok else '失败（未找到）'}: builds={lib['build_count']}")
    elif args.cmd == "rollback":
        lib = updater.rollback(backup_filename=args.backup)
        print(f"已回滚至 version={lib['version']}, builds={lib['build_count']}")
    elif args.cmd == "validate":
        lib = updater.load_dist()
        ok, errs = validate_built_library(lib)
        print(f"校验{'通过' if ok else '失败'}: heroes={lib.get('hero_count')}, builds={lib.get('build_count')}")
        for e in errs:
            print("  ERROR:", e)
        raise SystemExit(0 if ok else 1)
    elif args.cmd == "evaluate":
        lib = updater.load_dist()
        gear = json.loads(Path(args.file).read_text(encoding="utf-8"))
        res = evaluate_gear(gear, lib["builds"], tier=args.tier)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd in ("calibrate-profile", "audit-budget"):
        manager = AccountProfileManager(ROOT)
        try:
            if args.cmd == "calibrate-profile":
                modes, goal = args.modes.split(","), args.goal
                stage, budgets = "late_pvp", None
            else:
                previous = (manager.load() or {}).get("meta", {})
                modes, goal = previous.get("modes", ["RTA", "GVG"]), previous.get("goal_mode", "balanced")
                stage = previous.get("stage_preset", "late_pvp")
                budgets = dict(zip(POOLS, (args.equip_charms, args.acc_charms)))
            profile, report = build_profile_from_gear_txt(
                args.file, updater.load_dist()["builds"], modes, goal, stage_preset=stage, budgets=budgets)
            if args.cmd == "calibrate-profile":
                manager.save(profile)
                print(f"已保存 {manager.path} · 导入 {profile['meta']['gear_count']} 件")
                for pool in report["pools"].values():
                    print(f"{pool['name']}池线：{pool['pool_line']:g}")
                print("套装部位短板（池线按库存推定）：")
                if not report["shortages"]:
                    print("  主力套装暂无数量缺口，按核心换代线选强。")
                for row in report["shortages"]:
                    print(f"  {VALID_SETS[row['set']]} · {SLOT_NAMES[row['slot']]}：{row['band']} "
                          f"（{row['supply_at_meta']}/{row['demand_k']:g}）")
            else:
                print("\n".join(report_lines(report)))
                if args.output:
                    for path in export_report(report, args.output, args.format or ("md", "csv")):
                        print(f"报告：{path}")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            parser.error(str(exc))
    elif args.cmd == "serve":
        run_server(ROOT, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
