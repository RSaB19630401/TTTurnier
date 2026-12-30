"""End-to-End-Test der API gegen SQLite (spiegelt die D1-Semantik).

Die eigentliche Domänenlogik (Rangliste/Auslosung) ist separat getestet; hier
geht es um die SQL-Persistenz und die Endpunkt-Verkettung. Der Cloudflare-Worker
selbst (ASGI-Bridge + D1-Binding) ist nur eine dünne, dokumentierte Schicht
darüber und in dieser Umgebung nicht ausführbar.
"""
import os, sys, pathlib, sqlite3

HERE = pathlib.Path(__file__).resolve().parent
SRC = HERE.parent / "src"
sys.path.insert(0, str(SRC))

from fastapi.testclient import TestClient
from db import SqliteDB
import app as appmod

MIGRATIONS = HERE.parent / "migrations"


def apply_migrations(db):
    """Alle Migrationen in Reihenfolge einspielen (wie run_local.py); vorhandene Spalten werden übersprungen."""
    for f in sorted(MIGRATIONS.glob("*.sql")):
        raw = f.read_text(encoding="utf-8")
        sql = "\n".join(l for l in raw.splitlines() if not l.strip().startswith("--"))
        for stmt in [x.strip() for x in sql.split(";") if x.strip()]:
            try:
                db.con.execute(stmt)
            except sqlite3.OperationalError as e:
                msg = str(e).lower()
                if "duplicate column" in msg or "already exists" in msg:
                    continue
                raise
    db.con.commit()


def make_client():
    db = SqliteDB(":memory:")
    apply_migrations(db)
    appmod.app.dependency_overrides[appmod.get_db] = lambda: db
    return TestClient(appmod.app), db


def seed_clubs_players(c, n_clubs=2, n_players=8):
    clubs = [c.post("/api/clubs", json={"name": f"Verein {i+1}"}).json() for i in range(n_clubs)]
    pids = []
    for i in range(n_players):
        p = c.post("/api/players", json={"first_name": f"P{i+1}", "last_name": "T",
                                         "club_id": clubs[i % n_clubs]["id"]}).json()
        pids.append(p["id"])
    return clubs, pids


def play_all_group(c, cid, home_wins=True):
    ms = c.get(f"/api/competitions/{cid}/matches").json()
    for m in ms:
        c.post(f"/api/matches/{m['id']}/result", json={"sets": [[11, 5], [11, 7], [11, 9]]})
    return len(ms)


def test_group_ko_full():
    c, _ = make_client()
    _, pids = seed_clubs_players(c, 2, 8)
    comp = c.post("/api/competitions", json={"name": "GK", "mode": "group_ko",
                                             "group_count": 2, "advance_per_group": 2}).json()
    cid = comp["id"]
    c.put(f"/api/competitions/{cid}/entries", json={"player_ids": pids, "seeded_ids": pids[:2]})
    dr = c.post(f"/api/competitions/{cid}/draw?seed=7").json()
    assert dr["ok"]
    n = play_all_group(c, cid)
    assert n == 12  # 2 Gruppen à 4 -> je 6 Spiele
    rk = c.get(f"/api/competitions/{cid}/ranking").json()
    assert len(rk["groups"]) == 2 and len(rk["groups"][0]["rows"]) == 4
    bk = c.post(f"/api/competitions/{cid}/build_ko?seed=3").json()
    assert bk["ok"]
    # KO ausspielen
    for _ in range(4):
        br = c.get(f"/api/competitions/{cid}/bracket").json()
        for m in br["matches"]:
            if m["home"] and m["away"] and not m["winner"]:
                c.post(f"/api/matches/{m['id']}/result", json={"sets": [[11, 4], [11, 5], [11, 6]]})
    br = c.get(f"/api/competitions/{cid}/bracket").json()
    assert br["champion"] is not None
    print("group_ko: Sieger =", br["champion_name"], "| KO-Runden =", br["rounds"])


def test_ko_only_with_bye():
    c, _ = make_client()
    _, pids = seed_clubs_players(c, 3, 6)  # 6 -> Baumgröße 8, also 2 Freilose
    comp = c.post("/api/competitions", json={"name": "KO", "mode": "ko"}).json()
    cid = comp["id"]
    c.put(f"/api/competitions/{cid}/entries", json={"player_ids": pids, "seeded_ids": pids[:2]})
    dr = c.post(f"/api/competitions/{cid}/draw?seed=1").json()
    assert dr["ok"]
    for _ in range(5):
        br = c.get(f"/api/competitions/{cid}/bracket").json()
        for m in br["matches"]:
            if m["home"] and m["away"] and not m["winner"] and not m["bye"]:
                c.post(f"/api/matches/{m['id']}/result", json={"sets": [[11, 3], [11, 3], [11, 3]]})
    br = c.get(f"/api/competitions/{cid}/bracket").json()
    assert br["rounds"] == 3 and br["champion"] is not None
    print("ko: Sieger =", br["champion_name"], "| Runden =", br["rounds"])


def test_round_system_ranking():
    c, _ = make_client()
    _, pids = seed_clubs_players(c, 1, 5)
    comp = c.post("/api/competitions", json={"name": "RS", "mode": "round_system"}).json()
    cid = comp["id"]
    c.put(f"/api/competitions/{cid}/entries", json={"player_ids": pids, "seeded_ids": []})
    c.post(f"/api/competitions/{cid}/draw?seed=2")
    n = play_all_group(c, cid)
    assert n == 10  # 5 Spieler -> C(5,2)=10 Spiele in einer Runde
    rk = c.get(f"/api/competitions/{cid}/ranking").json()
    assert len(rk["groups"]) == 1 and len(rk["groups"][0]["rows"]) == 5
    print("round_system: 1 Gruppe,", len(rk["groups"][0]["rows"]), "Spieler,", n, "Spiele")


def test_super_melee_blocks():
    """Super-Mêlée mit Sperrgruppen: Gruppenmitglieder werden nie Partner, niemand zweimal derselbe Partner."""
    c, _ = make_client()
    _, pids = seed_clubs_players(c, 2, 12)
    comp = c.post("/api/competitions", json={"name": "SM", "mode": "super_melee", "round_count": 6}).json()
    cid = comp["id"]
    blocks = {str(pids[0]): 1, str(pids[1]): 1, str(pids[2]): 1,      # Gruppe 1: 3 Spieler
              str(pids[3]): 2, str(pids[4]): 2,                        # Gruppe 2: 2 Spieler
              str(pids[5]): 3}                                         # Gruppe 3: nur 1 Spieler -> wirkungslos
    chk = c.post(f"/api/competitions/{cid}/melee/check", json={"player_ids": pids, "blocks": blocks}).json()
    assert chk["ok"] and chk["found"] == 6, chk
    r = c.put(f"/api/competitions/{cid}/entries", json={"player_ids": pids, "seeded_ids": [], "blocks": blocks})
    assert r.status_code == 200, r.text
    forbidden = {frozenset((pids[0], pids[1])), frozenset((pids[0], pids[2])), frozenset((pids[1], pids[2])),
                 frozenset((pids[3], pids[4]))}
    seen = set()
    for rnd in range(1, 7):
        d = c.post(f"/api/competitions/{cid}/melee/draw?seed=3")
        assert d.status_code == 200, d.text
        st = c.get(f"/api/competitions/{cid}/melee").json()
        teams = []
        for g in st["rounds"][-1]["games"]:
            teams += [frozenset(g["home"]), frozenset(g["away"])]
        if st["rounds"][-1]["bye"]:
            teams.append(frozenset(st["rounds"][-1]["bye"]["players"]))
        assert sorted(p for t in teams for p in t) == sorted(pids)       # jeder spielt genau einmal pro Runde
        for t in teams:
            assert t not in forbidden, f"Gesperrtes Paar in Runde {rnd}"
            assert t not in seen, f"Partner-Wiederholung in Runde {rnd}"
            seen.add(t)
        for g in st["rounds"][-1]["games"]:
            c.post(f"/api/matches/{g['id']}/result", json={"sets": [[11, 5], [11, 7], [11, 9]]})
    assert len(seen) == 6 * 6
    print("super_melee mit Sperren: 6 Runden, 36 Teams, keine gesperrten Paare, keine Wiederholung")


def test_super_melee_blocks_too_many_rounds():
    """Mehr Runden als mit den Sperren möglich: Auslosung wird mit klarer Meldung abgelehnt, nichts wird ausgelost."""
    c, _ = make_client()
    _, pids = seed_clubs_players(c, 2, 8)
    comp = c.post("/api/competitions", json={"name": "SM2", "mode": "super_melee", "round_count": 7}).json()
    cid = comp["id"]
    blocks = {str(pids[0]): 1, str(pids[1]): 1}
    chk = c.post(f"/api/competitions/{cid}/melee/check", json={"player_ids": pids, "blocks": blocks}).json()
    assert not chk["ok"] and chk["bound"] == 6 and chk["found"] <= 6, chk
    c.put(f"/api/competitions/{cid}/entries", json={"player_ids": pids, "seeded_ids": [], "blocks": blocks})
    d = c.post(f"/api/competitions/{cid}/melee/draw")
    assert d.status_code == 400 and "Setzung" in d.json()["detail"], d.text
    assert c.get(f"/api/competitions/{cid}/melee").json()["rounds"] == []
    # Gruppe zu groß (5 von 8) -> keine Runde möglich
    big = {str(p): 1 for p in pids[:5]}
    chk = c.post(f"/api/competitions/{cid}/melee/check", json={"player_ids": pids, "blocks": big}).json()
    assert not chk["ok"] and chk["bound"] == 0


def test_super_melee_without_blocks_unchanged():
    """Ohne Sperren bleibt es beim Kreisverfahren (N-1 Runden möglich)."""
    c, _ = make_client()
    _, pids = seed_clubs_players(c, 2, 8)
    comp = c.post("/api/competitions", json={"name": "SM3", "mode": "super_melee", "round_count": 7}).json()
    cid = comp["id"]
    chk = c.post(f"/api/competitions/{cid}/melee/check", json={"player_ids": pids, "blocks": {}}).json()
    assert chk["ok"] and chk["found"] == 7
    c.put(f"/api/competitions/{cid}/entries", json={"player_ids": pids, "seeded_ids": []})
    assert c.post(f"/api/competitions/{cid}/melee/draw").status_code == 200


def test_live_view_open_games_and_key():
    """Leseansicht: offene Spiele + Tabelle, Zugriff nur mit Schlüssel (APP_VIEW_KEY)."""
    import asyncio
    from starlette.requests import Request
    from fastapi import HTTPException
    c, db = make_client()
    _, pids = seed_clubs_players(c, 2, 4)
    comp = c.post("/api/competitions", json={"name": "Live", "mode": "round_system"}).json()
    cid = comp["id"]
    c.put(f"/api/competitions/{cid}/entries", json={"player_ids": pids, "seeded_ids": []})
    # vor der Auslosung (status setup) taucht der Wettbewerb nicht auf
    assert c.get("/api/live").json()["wettbewerbe"] == []
    c.post(f"/api/competitions/{cid}/draw?seed=2")
    live = c.get("/api/live").json()
    assert len(live["wettbewerbe"]) == 1
    w = live["wettbewerbe"][0]
    assert w["name"] == "Live" and len(w["offene_spiele"]) == 6      # 4 Spieler -> 6 Spiele, alle offen
    first = c.get(f"/api/competitions/{cid}/matches").json()[0]
    c.post(f"/api/matches/{first['id']}/result", json={"sets": [[11, 5], [11, 7], [11, 9]]})
    w = c.get("/api/live").json()["wettbewerbe"][0]
    assert len(w["offene_spiele"]) == 5 and len(w["tabelle"]) == 4    # gespieltes Spiel ist raus
    assert all(set(g) == {"phase", "runde", "heim", "gast", "zwischenstand"} for g in w["offene_spiele"])

    # Schlüsselprüfung direkt gegen den Endpunkt (wie im Worker, mit Umgebung)
    class Env:                     # ohne APP_VIEW_KEY: Leseansicht aus
        pass
    class EnvKey:
        APP_VIEW_KEY = "geheim123"
    def call(env, key):
        scope = {"type": "http", "method": "GET", "path": "/api/live", "headers": [], "query_string": b"", "env": env}
        appmod._LIVE_CACHE.update(t=0.0, data=None)
        return asyncio.run(appmod.live_view(Request(scope), key, db))
    for env, key in ((Env, "x"), (EnvKey, ""), (EnvKey, "falsch"), (EnvKey, "geheim12"), (EnvKey, "geheim1234")):
        try:
            call(env, key); assert False, "hätte abgelehnt werden müssen"
        except HTTPException as e:
            assert e.status_code == 403
    ok = call(EnvKey, "geheim123")
    assert len(ok["wettbewerbe"][0]["offene_spiele"]) == 5
    print("live: Schlüssel geprüft, 5 offene Spiele, Tabelle vorhanden")


def _status(c, cid):
    return next(x for x in c.get("/api/competitions").json() if x["id"] == cid)


def test_status_finished_group_and_ko():
    """Status wird automatisch „beendet“ (deutsch angezeigt) und bei nachträglicher Änderung wieder „läuft“."""
    c, db = make_client()
    _, pids = seed_clubs_players(c, 2, 4)
    comp = c.post("/api/competitions", json={"name": "RS", "mode": "round_system"}).json()
    cid = comp["id"]
    assert _status(c, cid)["status_label"] == "Einrichtung"
    c.put(f"/api/competitions/{cid}/entries", json={"player_ids": pids, "seeded_ids": []})
    c.post(f"/api/competitions/{cid}/draw?seed=2")
    assert _status(c, cid)["status_label"] == "ausgelost"
    ms = c.get(f"/api/competitions/{cid}/matches").json()
    for m in ms[:-1]:
        c.post(f"/api/matches/{m['id']}/result", json={"sets": [[11, 5], [11, 7], [11, 9]]})
    assert _status(c, cid)["status"] != "finished"
    c.post(f"/api/matches/{ms[-1]['id']}/result", json={"sets": [[11, 5], [11, 7], [11, 9]]})
    st = _status(c, cid)
    assert st["status"] == "finished" and st["status_label"] == "beendet"
    assert c.get("/api/live").json()["wettbewerbe"] == []                       # beendet -> nicht mehr in der Leseansicht
    c.post(f"/api/matches/{ms[0]['id']}/result", json={"sets": []})            # Ergebnis nachträglich entfernt
    assert _status(c, cid)["status"] == "running"
    assert len(c.get("/api/live").json()["wettbewerbe"]) == 1

    # Bestand: ein fertig gespielter Wettbewerb, der noch auf „running“ steht, wird beim Laden der Liste nachgezogen
    c.post(f"/api/matches/{ms[0]['id']}/result", json={"sets": [[11, 5], [11, 7], [11, 9]]})
    asyncio_run(db.execute("UPDATE competitions SET status='running' WHERE id=?", (cid,)))
    assert _status(c, cid)["status"] == "finished"

    # KO: fertig, sobald der Sieger feststeht
    ko = c.post("/api/competitions", json={"name": "KO", "mode": "ko"}).json()["id"]
    c.put(f"/api/competitions/{ko}/entries", json={"player_ids": pids, "seeded_ids": []})
    c.post(f"/api/competitions/{ko}/draw?seed=1")
    for _ in range(3):
        assert _status(c, ko)["status"] != "finished" or _ == 2
        for m in c.get(f"/api/competitions/{ko}/bracket").json()["matches"]:
            if m["home"] and m["away"] and not m["winner"] and not m["bye"]:
                c.post(f"/api/matches/{m['id']}/result", json={"sets": [[11, 4], [11, 5], [11, 6]]})
    assert _status(c, ko)["status"] == "finished"


def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)


def test_status_finished_super_melee():
    """Super-Mêlée: erst nach der letzten geplanten Runde mit allen Ergebnissen „beendet“."""
    c, _ = make_client()
    _, pids = seed_clubs_players(c, 2, 8)
    cid = c.post("/api/competitions", json={"name": "SM", "mode": "super_melee", "round_count": 2}).json()["id"]
    c.put(f"/api/competitions/{cid}/entries", json={"player_ids": pids, "seeded_ids": []})
    for rnd in (1, 2):
        c.post(f"/api/competitions/{cid}/melee/draw?seed=1")
        st = c.get(f"/api/competitions/{cid}/melee").json()
        games = st["rounds"][-1]["games"]
        for g in games[:-1]:
            c.post(f"/api/matches/{g['id']}/result", json={"sets": [[11, 5], [11, 7], [11, 9]]})
        assert _status(c, cid)["status"] == "running"                  # letzte Partie der Runde noch offen
        c.post(f"/api/matches/{games[-1]['id']}/result", json={"sets": [[11, 5], [11, 7], [11, 9]]})
        assert _status(c, cid)["status"] == ("finished" if rnd == 2 else "running")
    assert _status(c, cid)["status_label"] == "beendet"


if __name__ == "__main__":
    test_group_ko_full()
    test_ko_only_with_bye()
    test_round_system_ranking()
    test_super_melee_blocks()
    test_super_melee_blocks_too_many_rounds()
    test_super_melee_without_blocks_unchanged()
    test_live_view_open_games_and_key()
    test_status_finished_group_and_ko()
    test_status_finished_super_melee()
    print("\nAlle Durchläufe OK.")
