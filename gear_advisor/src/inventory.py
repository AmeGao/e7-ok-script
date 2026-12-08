"""Local Fribbels inventory, precomputed evaluations and exact appearance matching."""

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from .gs_engine import evaluate_gear


# Bump this when the rules or stored gear representation change.
EVALUATION_VERSION = 3


def scoring_context(library, tier):
    # Mode tags only affect the separate strategy profile, never legacy scores.
    builds = [{k: v for k, v in build.items() if k != "modes"} for build in library.get("builds", [])]
    context = [EVALUATION_VERSION, tier, builds]
    return sha256(json.dumps(context, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _stat_key(stat):
    return stat["type"], round(stat["value"] + 1e-8)


def appearance_key(gear):
    main = _stat_key(gear["main"])
    subs = tuple(sorted(_stat_key(stat) for stat in gear["substats"]))
    return gear["gear"], gear["rank"], gear["set"], gear["level"], gear["enhance"], main, subs


def _stat_profile(appearance):
    return appearance[:2] + appearance[3:]


def _number(value):
    if type(value) not in (int, float) or not 0 <= value <= 99999:
        raise ValueError("属性数值无效")
    return value


def read_fribbels(path, *, include_hero_context=False):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("请选择包含 items 的 Fribbels 装备存档")
    heroes = data.get("heroes") or []
    if not isinstance(heroes, list):
        raise ValueError("存档的 heroes 字段格式错误")
    owners = {
        str(hero.get("ingameId") or hero["id"]): str(hero.get("name") or "")
        for hero in heroes if isinstance(hero, dict) and (hero.get("ingameId") or hero.get("id"))
    }
    entries = {}
    for position, item in enumerate(data["items"], 1):
        try:
            instance_id = item.get("ingameId") or item.get("id")
            storage_id = str(instance_id) if instance_id is not None else f"file:{position}"
            main = item["main"]
            subs = item["substats"]
            gear = {
                "gear": item.get("gear") or "",
                "rank": item["rank"],
                "set": item.get("set") or "",
                "level": int(_number(item["level"])),
                "enhance": int(_number(item["enhance"])),
                "main": {"type": main.get("type") or "", "value": round(_number(main["value"]) + 1e-8)},
                "substats": [{"type": stat["type"], "value": _number(stat["value"])} for stat in subs],
                "modified": bool(item.get("modified") or any(stat.get("modified") for stat in subs)),
                "reforgeable": item.get("reforgeable", True),
            }
            if gear["enhance"] > 15:
                raise ValueError("强化等级超出范围")
            owner_id = str(item.get("ingameEquippedId", item.get("equippedById", ""))).strip()
            if owner_id.lower() in ("", "0", "undefined", "null", "none"):
                owner_id = ""
            entries[storage_id] = {
                "id": instance_id,
                "gear": gear,
                "owner": (owners.get(owner_id) or "英雄未对应") if owner_id else "",
            }
            if include_hero_context:
                entries[storage_id]["equipped"] = bool(owner_id)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as error:
            raise ValueError(f"存档第 {position} 件装备的格式无效") from error
    if not entries:
        raise ValueError("存档没有装备")
    summary = {"source": Path(path).name, "hero_count": len(owners), "items": list(entries.values())}
    if include_hero_context:
        summary["hero_rows"] = [hero for hero in heroes if isinstance(hero, dict)]
    return summary


class Inventory:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.context = snapshot["context"]
        self.items = snapshot["items"]
        self.by_appearance = defaultdict(list)
        self.by_stat_profile = defaultdict(list)
        for item in self.items:
            appearance = appearance_key(item["gear"])
            self.by_appearance[appearance].append(item)
            self.by_stat_profile[_stat_profile(appearance)].append(item)

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def lookup(self, gear, context):
        if self.context != context:
            return None, "装备库评分正在更新"
        if gear.get("_level_candidates"):
            return None, "截图装备等级待确认"
        try:
            appearance = appearance_key(gear)
            set_score = gear.get("_set_score")
            if set_score is not None and set_score < 0.70 and gear["enhance"] == 15 and len(gear["substats"]) == 4:
                # A weak badge cannot distinguish identical stat profiles across different sets.
                candidates = self.by_stat_profile.get(_stat_profile(appearance), ())
            else:
                candidates = self.by_appearance.get(appearance, ())
        except (KeyError, TypeError, ValueError):
            candidates = ()
        if len(candidates) == 1:
            return candidates[0], ""
        if candidates:
            return None, f"装备库中有 {len(candidates)} 件完全同词条的装备"
        return None, "未匹配库存。装备可能已变动，可校对截图或重新导入"


def build_inventory(source, library, tier, destination, progress=lambda *_: None):
    snapshot = read_fribbels(source) if isinstance(source, (str, Path)) else source
    total = len(snapshot["items"])
    items = []
    for index, item in enumerate(snapshot["items"], 1):
        gear = item["gear"]
        result = evaluate_gear(gear, library.get("builds", []), tier=tier, recorded=True)
        items.append({**item, "evaluation": result})
        if index % 25 == 0 or index == total:
            progress(index, total)
    if isinstance(source, (str, Path)):
        snapshot = {**snapshot, "source_path": str(Path(source).resolve())}
    inventory = Inventory({**snapshot, "items": items, "context": scoring_context(library, tier),
                           "evaluation_version": EVALUATION_VERSION})
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", mode="w", encoding="utf-8", delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            json.dump(inventory.snapshot, temporary, ensure_ascii=False, separators=(",", ":"))
            temporary.close()
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)
    return inventory
