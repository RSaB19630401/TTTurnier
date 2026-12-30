"""
Super-Mêlée – rundenweise zufällige Doppel mit der harten Regel
„nie zweimal derselbe Partner".

Partnerbildung über die Kreismethode (1-Faktorisierung des vollständigen
Graphen K_N für gerade N): sie zerlegt die N Spieler in N-1 Runden zu je N/2
Paaren, sodass jedes mögliche Paar genau einmal vorkommt. Damit sind bis zu
N-1 Runden garantiert partner-konfliktfrei. Die Paare werden anschließend
(zufällig) zu Spielen (Doppel gegen Doppel) zusammengestellt; bei ungerader
Paarzahl erhält ein Paar ein Freilos.
"""
from __future__ import annotations
import random


def partner_rounds(n: int) -> list[list[tuple[int, int]]]:
    """Alle N-1 partnerfreien Runden für gerade N. Rückgabe je Runde: Liste von Paaren (Indexpaare 0..n-1)."""
    if n % 2 != 0 or n < 2:
        raise ValueError("Teilnehmerzahl muss gerade und >= 2 sein.")
    arr = list(range(n))
    rounds = []
    for _ in range(n - 1):
        pairs = [(arr[i], arr[n - 1 - i]) for i in range(n // 2)]
        rounds.append(pairs)
        arr = [arr[0]] + [arr[-1]] + arr[1:-1]  # rotieren, arr[0] fix
    return rounds


def max_rounds(n: int) -> int:
    return n - 1


# ------------------------------------------------------------ Sperrgruppen ----
# Eine Sperrgruppe ist eine Liste von Spieler-Indizes (0..n-1), von denen keine
# zwei jemals Partner werden dürfen (als Gegner dürfen sie sich treffen).
# Ohne Sperren bleibt alles beim Kreisverfahren (garantiert N-1 Runden). Mit
# Sperren fehlen dem „Partner-Graphen“ Kanten; dann wird der Rundenplan gesucht.

def blocked_pairs(blocks) -> set[tuple[int, int]]:
    """Alle Paare (kleiner, größer), die wegen der Sperrgruppen nie Partner sein dürfen."""
    out: set[tuple[int, int]] = set()
    for g in blocks:
        g = list(g)
        for i in range(len(g)):
            for j in range(i + 1, len(g)):
                out.add((min(g[i], g[j]), max(g[i], g[j])))
    return out


def rounds_upper_bound(n: int, blocks) -> int:
    """Obere Schranke der Rundenzahl: Jeder Spieler braucht pro Runde einen neuen, erlaubten
    Partner; ein Mitglied einer Gruppe mit k Spielern hat nur n-k erlaubte Partner. Außerdem
    brauchen k Gruppenmitglieder k verschiedene Partner außerhalb der Gruppe (k <= n-k)."""
    if n < 2 or n % 2:
        return 0
    bound = n - 1
    for g in blocks:
        k = len(set(g))
        if k >= 2:
            if 2 * k > n:
                return 0
            bound = min(bound, n - k)
    return max(0, bound)


class _OutOfBudget(Exception):
    pass


def _circle_best(n, forb, rng, tries=200):
    """Kreisverfahren mit zufällig umbenannten Spielern: nimmt die Runden, in denen kein gesperrtes
    Paar vorkommt, und behält die beste Umbenennung."""
    base = partner_rounds(n)
    best: list[list[tuple[int, int]]] = []
    for _ in range(tries):
        perm = list(range(n))
        rng.shuffle(perm)
        ok = []
        for rnd in base:
            mapped = [(perm[a], perm[b]) for a, b in rnd]
            if all((min(a, b), max(a, b)) not in forb for a, b in mapped):
                ok.append(mapped)
        if len(ok) > len(best):
            best = ok
    return best


def _dfs_plan(n, forb, want, rng, budget):
    """Allgemeine Suche (Tiefensuche mit Rückverfolgung): `want` kantendisjunkte perfekte
    Paarungen im Graphen „alle Paare außer gesperrten“. Liefert die längste gefundene Folge."""
    avail = [set(range(n)) - {i} for i in range(n)]
    for a, b in forb:
        avail[a].discard(b)
        avail[b].discard(a)
    plan: list[list[tuple[int, int]]] = []
    best: list[list[tuple[int, int]]] = []
    steps = [0]

    def matchings(rem):
        steps[0] += 1
        if steps[0] > budget:
            raise _OutOfBudget()
        if not rem:
            yield []
            return
        v = min(rem, key=lambda x: (len(avail[x] & rem), x))   # engste Stelle zuerst
        cands = list(avail[v] & rem)
        rng.shuffle(cands)
        for u in cands:
            for rest in matchings(rem - {v, u}):
                yield [(v, u)] + rest

    def go(depth):
        nonlocal best
        if len(plan) > len(best):
            best = [list(m) for m in plan]
        if depth == want:
            return True
        for m in matchings(frozenset(range(n))):
            for a, b in m:
                avail[a].discard(b)
                avail[b].discard(a)
            plan.append(m)
            if go(depth + 1):
                return True
            plan.pop()
            for a, b in m:
                avail[a].add(b)
                avail[b].add(a)
        return False

    try:
        go(0)
    except _OutOfBudget:
        pass
    return best


def plan_rounds(n: int, rounds_wanted: int, blocks=(), seed: int = 0, budget: int = 30000):
    """Rundenplan [Runde -> [(i, j), ...]] ohne Partner-Wiederholung und ohne gesperrte Paare.
    Bei gleicher Eingabe (n, Sperren, seed) immer derselbe Plan. Das Ergebnis kann kürzer als
    `rounds_wanted` sein: dann sind mit den Sperren nicht mehr Runden gefunden worden."""
    if n < 2 or n % 2:
        raise ValueError("Teilnehmerzahl muss gerade und >= 2 sein.")
    forb = blocked_pairs(blocks)
    if not forb:
        return partner_rounds(n)[:rounds_wanted]
    target = min(rounds_wanted, rounds_upper_bound(n, blocks))
    if target <= 0:
        return []
    rng = random.Random(seed)
    best = _circle_best(n, forb, rng)
    if len(best) >= target:
        return best[:target]
    dfs = _dfs_plan(n, forb, target, rng, budget)
    return (dfs if len(dfs) > len(best) else best)[:target]


def draw_round(pair_indices, player_ids, rng: random.Random):
    """Aus den Paaren einer Runde Spiele bilden (Doppel gegen Doppel).
    Rückgabe: (games, bye) – games = Liste [(team_a, team_b)], bye = Paar oder None."""
    pairs = [(player_ids[a], player_ids[b]) for (a, b) in pair_indices]
    rng.shuffle(pairs)
    bye = None
    if len(pairs) % 2 == 1:
        bye = pairs.pop()          # ein Paar erhält Freilos
    games = [(pairs[i], pairs[i + 1]) for i in range(0, len(pairs), 2)]
    return games, bye


# --------------------------------------------------------------- Wertung ------
def standings(player_ids, results):
    """results: Liste von dicts je gespieltem Spiel/Freilos:
       {'players':[ids...], 'points': {id: siegpunkte}, 'diff': {id: ball-/satzdifferenz}}
    Rückgabe: sortierte Rangliste [{player, points, diff, games}]."""
    agg = {pid: {"points": 0, "diff": 0, "games": 0} for pid in player_ids}
    for r in results:
        for pid in r["players"]:
            agg[pid]["points"] += r["points"].get(pid, 0)
            agg[pid]["diff"] += r["diff"].get(pid, 0)
            agg[pid]["games"] += 1
    rows = [{"player": pid, **agg[pid]} for pid in player_ids]
    rows.sort(key=lambda x: (-x["points"], -x["diff"], x["player"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return rows
