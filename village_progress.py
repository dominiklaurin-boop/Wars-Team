"""Read home-village building snapshots from the in-game export."""
import json
from collections import Counter, defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

HALL = 1000001
WALL = 1000010
NAMES = {
    1000000: "Camp militaire", HALL: "Hôtel de ville", 1000002: "Extracteur d’élixir",
    1000003: "Réservoir d’élixir", 1000004: "Mine d’or", 1000005: "Réserve d’or",
    1000006: "Caserne", 1000007: "Laboratoire", 1000008: "Canon", 1000009: "Tour d’archers",
    WALL: "Remparts", 1000011: "Tour de sorciers", 1000012: "Défense antiaérienne",
    1000013: "Mortier", 1000014: "Château de clan", 1000015: "Cabane d’ouvrier",
    1000019: "Tesla camouflée", 1000020: "Usine de sorts", 1000021: "Arc-X",
    1000023: "Foreuse d’élixir noir", 1000024: "Réservoir d’élixir noir",
    1000026: "Caserne noire", 1000027: "Tour de l’enfer", 1000028: "Propulseur d’air",
    1000029: "Usine de sorts noirs", 1000031: "Aigle artilleur", 1000032: "Tour à bombes",
    1000059: "Atelier", 1000064: "Cabane de B.O.B", 1000067: "Catapulte",
    1000068: "Animalerie", 1000070: "Forge", 1000071: "Hall des héros",
    1000072: "Tour de sorts", 1000077: "Monolithe", 1000079: "Tour multi-engrenages",
    1000084: "Tour d’archers multiple", 1000085: "Canon à ricochet",
    1000086: "Tour de vengeance", 1000089: "Crache-feu", 1000093: "Cabane des assistants",
    1000097: "Station d’artisanat", 1000102: "Super tour de sorciers",
    1000106: "Caserne d’escouade", 1000107: "Tour à pointes", 1000108: "Tour de pétards",
}
# Highest wall tier at each supported Town Hall. Counts refer to placed segments.
WALL_CAP = {hall: hall if hall <= 8 else hall + 1 for hall in range(2, 20)}

def parse_export(raw, tag, now):
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("Colle le texte complet de l’export du jeu.") from None
    if not isinstance(data, dict) or data.get("tag") != tag:
        raise ValueError("L’identifiant de cet export doit correspondre à celui de la fiche.")
    stamp = data.get("timestamp")
    if type(stamp) is not int or not 1 <= stamp <= now + 300:
        raise ValueError("La date du relevé est invalide.")
    buildings = data.get("buildings")
    if not isinstance(buildings, list) or not 1 <= len(buildings) <= 2500:
        raise ValueError("Les bâtiments du village principal sont absents ou illisibles.")
    totals = defaultdict(lambda: [0, 0])
    for item in buildings:
        if not isinstance(item, dict):
            raise ValueError("Entrée de bâtiment invalide.")
        kind, level = item.get("data"), item.get("lvl")
        count, timer = item.get("cnt", 1), item.get("timer", 0)
        if not all(type(n) is int for n in (kind, level, count, timer)) or not (
            1000000 <= kind < 2000000 and 0 <= level <= 100 and 1 <= count <= 1000 and timer >= 0
        ):
            raise ValueError("Un bâtiment contient un niveau, une quantité ou une durée illisible.")
        row = totals[kind, level]
        row[0] += count
        if timer:
            row[1] += count
    if sum(count for (kind, level), (count, _) in totals.items() if kind == HALL and level > 0) != 1:
        raise ValueError("L’hôtel de ville doit figurer une fois dans le relevé.")
    return stamp, [[kind, level, *values] for (kind, level), values in sorted(totals.items())]

def village_summary(records):
    if not records:
        return None
    stamp, rows = records[0]
    hall = next(level for kind, level, _, _ in rows if kind == HALL and level > 0)
    cap = WALL_CAP.get(hall)
    previous = defaultdict(Counter)
    if len(records) > 1:
        for kind, level, count, _ in records[1][1]:
            previous[kind][level] += count
    current = defaultdict(Counter)
    active = Counter()
    for kind, level, count, busy in rows:
        current[kind][level] += count
        active[kind] += busy
    buildings, changes = [], []
    for kind, levels in current.items():
        name = NAMES.get(kind, f"Bâtiment {kind}")
        if kind != WALL:
            buildings.append((name, sorted(levels.items()), active[kind]))
        before = previous.get(kind)
        if before and sum(levels.values()) >= sum(before.values()):
            # Grouped exports lack individual IDs. Unmatched old levels give a lower bound.
            gained = sum((before - levels).values())
            if gained:
                changes.append((name, gained))
    walls = current[WALL]
    return dict(date=datetime.fromtimestamp(stamp, ZoneInfo("America/Toronto")).strftime("%Y-%m-%d à %H h %M"),
                hall=hall, cap=cap, total=sum(walls.values()), maxed=walls[cap],
                walls=sorted(walls.items()), buildings=sorted(buildings), compared=len(records)>1,
                changes=sorted(changes))
