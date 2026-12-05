# Blickrichtung an der Werkbank prüfen

Der Test erzeugt ein synthetisches 360°-Video aus einer farbigen Kalibriertafel. Rot markiert die Schraube, Blau das Werkzeug und Grün die beiden Hände. Die Tafel liegt seitlich von der Kamera. Kopfhaltung, Kontakt und Verdeckung kommen aus vorgegebenen Beobachtungen. Damit lässt sich die Schnittentscheidung unabhängig von der Bilderkennung prüfen.

```bash
python3 examples/workbench/replay.py work/werkbank
```

In `worksite/preview.mp4` ist zunächst der Tisch zu sehen. Nach 1,5 Sekunden bestätigtem Kontakt wird die Schraube bei Filmsekunde 2,5 größer. Ab Sekunde vier fehlen die Zielbeobachtungen und der Kopf zeigt zur Seite. Die Kamera hält das Detail kurz und öffnet anschließend wieder auf den Tisch.

In `looking-away/preview.mp4` bleiben Werkzeugbewegung und Kontakt gleich. Nur der Kopf zeigt während der Arbeit durchgehend von der Schraube weg. Der Ausschnitt bleibt weit. Der Test misst die sichtbare Größe der roten Marke und prüft in jeder Fassung alle 144 Bilder auf Schraube, Werkzeug und beide Handmarken.

Unter `seam/` liegen dieselben zwei Fassungen mit einer um 90° gedrehten Werkbank. Die Schraube liegt dort auf der Panoramanaht. Der Test dreht die Blickvektoren mit, vergleicht Schnittzeiten, Blickwinkel und Sichtfelder und prüft die vier Farbmarken in der Exportauflösung von 480 × 270 Pixeln.
