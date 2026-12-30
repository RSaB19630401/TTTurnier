-- Super-Mêlée: Sperrgruppen.
-- Spieler mit derselben Nummer (1..9) werden nie Partner (als Gegner dürfen sie sich treffen).
-- NULL = keine Sperrgruppe. Gespeichert wird je Meldung (entries), also mit den Teilnehmern
-- zusammen; das Neu-Melden der Teilnehmer ersetzt die Sperren automatisch.
ALTER TABLE entries ADD COLUMN melee_block INTEGER;
