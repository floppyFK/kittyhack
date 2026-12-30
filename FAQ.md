# FAQ

### [German version below / Deutsche Version weiter unten!](#deutsch)

# ENGLISH

We try to answer some frequently asked questions and share some neat tips and tricks in this section.

⚠️ Please bear in mind that some of these actions might void your warranty, damage your flap or interfere with several functions - any action is at your own risk and responsibility!

---

**1. Software and settings**

- [1.1 My Kittyflap keeps disappearing from my WLAN after a few hours](#11-my-kittyflap-keeps-disappearing-from-my-wlan-after-a-few-hours)
- [1.2 My Kittyflap has poor WLAN reception and loses the connection from time to time](#12-my-kittyflap-has-poor-wlan-reception-and-loses-the-connection-from-time-to-time)
- [1.3 The background turns gray or the content disappears on my phone](#13-the-background-turns-gray-or-the-content-disappears-on-my-phone)
- [1.4 Night mode / IR filter does not switch](#14-night-mode--ir-filter-does-not-switch)
- [1.5 Too many false prey detections / boxes in wrong places](#15-too-many-false-prey-detections--boxes-in-wrong-places)

**2. Hardware and sensors**

- [2.1 I want to improve the reception with an external antenna](#21-i-want-to-improve-the-reception-with-an-external-antenna)
- [2.2 I want to improve my infrared sensors](#22-i-want-to-improve-my-infrared-sensors)
- [2.3 Motion is constantly detected outside / my magnets trigger as if by magic](#23-motion-is-constantly-detected-outside--my-magnets-trigger-as-if-by-magic)
- [2.4 My magnets no longer unlock at all](#24-my-magnets-no-longer-unlock-at-all)

---

### 1.1 My Kittyflap keeps disappearing from my WLAN after a few hours
First, assign a fixed IP address to the Kittyflap in your router. This rules out one possible source of errors. The steps differ for each router, so please search for "[router model] assign fixed IP".

Kittyhack monitors the WLAN connection: if it fails, Kittyhack tries to reconnect. If that does not work, the Kittyflap restarts. Make sure that **Settings → Advanced → Monitor the WLAN connection** is enabled (this is the default). The option is not available in remote mode.

If the connection still drops regularly, the signal is probably too weak. Continue with [1.2](#12-my-kittyflap-has-poor-wlan-reception-and-loses-the-connection-from-time-to-time).

### 1.2 My Kittyflap has poor WLAN reception and loses the connection from time to time
The WLAN antenna is mounted on the outside of the Kittyflap, so the signal has to pass through an additional wall or door to reach your router. The integrated antenna is also not particularly strong.

- Check the signal strength in the **Info** section under **WLAN status**.
- Reduce the distance to the router or improve the WLAN coverage, for example with an access point near the flap.
- If the connection remains unreliable, increase **Settings → General → WLAN transmit power (dBm)** step by step. Keep the value as low as possible, because a high transmit power can interfere with the motion sensors (see [2.3](#23-motion-is-constantly-detected-outside--my-magnets-trigger-as-if-by-magic)).
- If none of this helps, you can install an [external antenna](#21-i-want-to-improve-the-reception-with-an-external-antenna).

### 1.3 The background turns gray or the content disappears on my phone
Smartphones and tablets suspend network connections to save power, for example when you switch to the home screen. Since v1.5 the page should reload automatically after a disconnect, and v3.0.0 made the connection on smartphones more reliable.

If the problem persists, update Kittyhack or reload the page manually.

### 1.4 Night mode / IR filter does not switch
The IR filter is controlled by the camera module itself, not by Kittyhack. If it never clicks when you cover it in daylight, the module may be defective or jammed by the upper mounting screw.

See: https://github.com/floppyFK/kittyhack/issues/81

### 1.5 Too many false prey detections / boxes in wrong places
If you still use an original Kittyflap model, results may be poor. Training your own model is recommended.

Guide: [Train your own AI models](https://github.com/floppyFK/kittyhack/wiki/%5BEN%5D-Kittyhack-v2.0-%E2%80%90-Train-own-AI%E2%80%90Models)

### 2.1 I want to improve the reception with an external antenna
⚠️ Disconnect the Kittyflap from the power supply before you open it.

**Installation**

First, drill a hole into the inner cover to mount the antenna later. This requires a delicate touch. I used a sharp 5 mm wood drill bit and then enlarged the hole step by step until the antenna base fitted well.

Do not mount the antenna yet! Because the electronics are located on the outside, you first have to open the Kittyflap at the black screws to expose the inside. As the cable is short, I routed it through the hole shown in the following picture and connected it to the Compute Module (see the second picture - circled in red).

![Antenna_2](https://github.com/user-attachments/assets/c90730e2-0d1e-431f-8a7a-c49c0e6227b2)
![CM_1](https://github.com/user-attachments/assets/d2fd90ea-f3ab-4172-be9f-d0e48170f19d)

This is the result:

![Antenna_1](https://github.com/user-attachments/assets/625ffa7f-3806-42d2-8092-06c24c2eda41)

**Activation**

The Compute Module uses its internal antenna by default. To switch to the external antenna, connect via SSH and open the boot configuration:

```bash
sudo nano /boot/firmware/config.txt
```

Add these lines at the end of the file, in the `[all]` section:

```ini
[all]
# Switch to external antenna
dtparam=ant2
```

Then restart the Kittyflap.

⚠️ Check the antenna and its connection **before** you change this setting. If the external antenna does not work, the Kittyflap is no longer reachable via WLAN after the restart. You can then only undo the change with an IO board, or you need another working antenna.

**Where to buy**

- Amazon: https://www.amazon.de/Waveshare-Compatible-Raspberry-Supports-Frequency/dp/B08RRX9H2Q/
- BerryBase: https://www.berrybase.de/antennenkit-fuer-raspberry-pi-compute-module-4-5
- Reichelt: https://www.reichelt.de/de/de/shop/produkt/raspberry_pi_-_compute_modul_4_5_antenne_2_4ghz_5_8ghz-290554

Only the matching connector matters, so there are certainly many other sources.

**Result**

The signal quality improved noticeably in a first test. Your results may differ.

| | Link Quality | Signal Level |
|---|---|---|
| Before | 🟡 53/70 | -57 dBm |
| After | 🟢 60/70 | -50 dBm |

### 2.2 I want to improve my infrared sensors
If you have problems, check these points first:

- **Solder joints:** Loose contacts and cold solder joints have been found several times.
- **Dirt:** Clean the sensor.
- **Mounting:** Check that the sensor holder is clipped in correctly and that the sensor is not rotated. This applies especially to the inner PIR sensor: even a slight rotation can cause problems. A picture of the correct position will follow.

[Picture PIR 1]

If a sensor is defective, the AM312 type should be a suitable replacement. This has not been confirmed yet, see [issue #185](https://github.com/floppyFK/kittyhack/issues/185).

### 2.3 Motion is constantly detected outside / my magnets trigger as if by magic
These causes are known so far:

- Movement at a great distance (e.g. trees, branches or a swing up to 10-15 m away!)
- Changes between sun and shade, and reflections
- Interference from the WLAN module or voltage fluctuations on the sensor lines

**Settings that can help**

- **Settings → General → WLAN transmit power (dBm):** Reduce the value if you have increased it.
- **Settings → Flap → Use camera for motion detection:** Kittyhack then uses the camera picture instead of the outside PIR sensor. This requires a good custom model.
- **Settings → Flap → Additionally require the outside PIR for camera-based entry** (since v3.0.0): Useful if the camera sometimes detects a cat that is not there.
- **Settings → Flap → Pause camera unlocking when nobody comes in** (since v3.0.4): Pauses unlocking by camera after several unlocks without entry.
- Do not allow entry for all cats if you do not need to. With that setting, any supposed motion outside can unlock the flap.

**Cover the sensor**

You can often block distant movement with simple means. Stick some opaque tape or another waterproof, opaque material onto the part of the sensor that causes the problem. In the picture you can see the tree (framed in red) that moves in a light wind and triggers the sensor.

[Picture PIR 2]

Covering the upper part of the outside PIR sensor hides this source of interference. Try out which area you have to cover so that the cat still triggers the sensor, but other movements do not.

[Picture PIR 3]

### 2.4 My magnets no longer unlock at all
Either the magnetic lock itself or its control circuit is defective. The wiki explains how to find the cause and repair it (in German, basic electronics knowledge required): [Repairing the magnetic lock control](https://github.com/floppyFK/kittyhack/wiki/Reparatur-von-defekter-Ansteuerung-der-Magnetschalter)

---

# DEUTSCH

In diesem Abschnitt versuchen wir auf häufig gestellte Fragen einzugehen und teilen ein paar nützliche Tipps und Tricks, wie ihr eure Kittyflap ein wenig verbessern könnt.

⚠️ Bitte habt dabei stets im Kopf, dass die hier beschriebenen Schritte eure Garantie beeinträchtigen, die Kittyflap beschädigen oder andere Funktionen beeinträchtigen könnten - ihr führt die Schritte auf eigenes Risiko durch und seid ausschließlich selbst verantwortlich!

---

**1. Software und Einstellungen**

- [1.1 Meine Kittyflap verschwindet nach einigen Stunden immer wieder aus meinem WLAN](#11-meine-kittyflap-verschwindet-nach-einigen-stunden-immer-wieder-aus-meinem-wlan)
- [1.2 Meine Kittyflap hat schlechten WLAN-Empfang und verliert immer mal wieder die Verbindung](#12-meine-kittyflap-hat-schlechten-wlan-empfang-und-verliert-immer-mal-wieder-die-verbindung)
- [1.3 Der Hintergrund wird grau oder Inhalte verschwinden am Smartphone](#13-der-hintergrund-wird-grau-oder-inhalte-verschwinden-am-smartphone)
- [1.4 Nachtmodus / IR-Filter schaltet nicht](#14-nachtmodus--ir-filter-schaltet-nicht)
- [1.5 Zu viele Fehlerkennungen / Boxen an falschen Stellen](#15-zu-viele-fehlerkennungen--boxen-an-falschen-stellen)

**2. Hardware und Sensoren**

- [2.1 Ich möchte meinen Empfang durch eine externe Antenne verbessern](#21-ich-möchte-meinen-empfang-durch-eine-externe-antenne-verbessern)
- [2.2 Ich möchte meine Infrarot-Sensoren verbessern](#22-ich-möchte-meine-infrarot-sensoren-verbessern)
- [2.3 Ständig wird außen Bewegung erkannt / meine Magnete lösen wie von Geisterhand aus](#23-ständig-wird-außen-bewegung-erkannt--meine-magnete-lösen-wie-von-geisterhand-aus)
- [2.4 Meine Magnete entriegeln gar nicht mehr](#24-meine-magnete-entriegeln-gar-nicht-mehr)

---

### 1.1 Meine Kittyflap verschwindet nach einigen Stunden immer wieder aus meinem WLAN
Weise der Kittyflap zunächst in deinem Router eine feste IP-Adresse zu. Das schließt schon mal eine mögliche Fehlerquelle aus. Da dies bei jedem Router anders funktioniert, suche am besten nach "[Router-Modell] feste IP vergeben".

Kittyhack überwacht die WLAN-Verbindung: Fällt sie aus, versucht Kittyhack, sie wiederherzustellen. Gelingt das nicht, startet die Kittyflap neu. Prüfe, ob **Einstellungen → Erweiterte Optionen → WLAN-Verbindung überwachen** aktiviert ist (das ist der Standard). Im Remote-Modus ist die Option nicht verfügbar.

Bricht die Verbindung trotzdem regelmäßig ab, ist das Signal vermutlich zu schwach. Weiter geht es dann mit [1.2](#12-meine-kittyflap-hat-schlechten-wlan-empfang-und-verliert-immer-mal-wieder-die-verbindung).

### 1.2 Meine Kittyflap hat schlechten WLAN-Empfang und verliert immer mal wieder die Verbindung
Die WLAN-Antenne ist auf der Außenseite der Kittyflap angebracht. Das Signal muss bis zu deinem Router somit eine zusätzliche Wand bzw. Tür durchdringen. Die integrierte Antenne ist zudem nicht gerade empfangsstark.

- Prüfe die Signalstärke in der Sektion **Info** unter **WLAN Status**.
- Verringere die Entfernung zum Router oder verbessere die WLAN-Abdeckung, z. B. mit einem Access Point in der Nähe der Klappe.
- Bleibt die Verbindung unzuverlässig, erhöhe schrittweise **Einstellungen → Allgemein → WLAN Sendeleistung (in dBm)**. Halte den Wert so niedrig wie möglich, da eine hohe Sendeleistung die Bewegungssensoren stören kann (siehe [2.3](#23-ständig-wird-außen-bewegung-erkannt--meine-magnete-lösen-wie-von-geisterhand-aus)).
- Hilft das alles nicht, kannst du eine [externe Antenne](#21-ich-möchte-meinen-empfang-durch-eine-externe-antenne-verbessern) einbauen.

### 1.3 Der Hintergrund wird grau oder Inhalte verschwinden am Smartphone
Smartphones und Tablets trennen Netzwerkverbindungen, um Energie zu sparen, z. B. wenn du auf den Homescreen wechselst. Seit v1.5 sollte die Seite nach einer Unterbrechung automatisch neu laden, und seit v3.0.0 bleibt die Verbindung auf Smartphones zuverlässiger bestehen.

Tritt das Problem weiterhin auf, aktualisiere Kittyhack oder lade die Seite manuell neu.

### 1.4 Nachtmodus / IR-Filter schaltet nicht
Der IR-Filter wird vom Kameramodul selbst gesteuert, nicht von Kittyhack. Wenn bei Tageslicht beim Abdecken kein „Klick“ zu hören ist, ist das Modul eventuell defekt oder wird durch die obere Montageschraube blockiert.

Siehe: https://github.com/floppyFK/kittyhack/issues/81

### 1.5 Zu viele Fehlerkennungen / Boxen an falschen Stellen
Falls du noch ein originales Kittyflap-Modell nutzt, können die Ergebnisse schlecht sein. Es ist sehr empfehlenswert, ein eigenes Modell zu trainieren.

Anleitung: [Eigene KI-Modelle trainieren](https://github.com/floppyFK/kittyhack/wiki/%5BDE%5D-Kittyhack-v2.0-%E2%80%90-Eigene-KI%E2%80%90Modelle-trainieren)

### 2.1 Ich möchte meinen Empfang durch eine externe Antenne verbessern
⚠️ Trenne die Kittyflap vom Strom, bevor du sie öffnest.

**Einbau**

Zunächst muss in die innere Abdeckung ein Loch gebohrt werden, in dem die Antenne später befestigt werden kann. Hierbei ist ein wenig Fingerspitzengefühl gefragt. Ich habe einen scharfen 5er-Holzbohrer verwendet und das Loch dann Schritt für Schritt vergrößert, bis der Antennenfuß gut gepasst hat.

Die Antenne kann dann aber noch nicht montiert werden! Da die Elektronik auf der Außenseite sitzt, muss zunächst die Kittyflap an den schwarzen Schrauben geöffnet und damit das Innere freigelegt werden. Das Kabel habe ich aufgrund der geringen Länge durch das im folgenden Bild gezeigte Loch geführt und mit dem Compute Module verbunden (siehe zweites Bild - rot eingekringelt).

![Antenne_2](https://github.com/user-attachments/assets/c90730e2-0d1e-431f-8a7a-c49c0e6227b2)
![CM_1](https://github.com/user-attachments/assets/d2fd90ea-f3ab-4172-be9f-d0e48170f19d)

So sieht das Ergebnis dann aus:

![Antenne_1](https://github.com/user-attachments/assets/625ffa7f-3806-42d2-8092-06c24c2eda41)

**Aktivierung**

Das Compute Module nutzt standardmäßig die interne Antenne. Um auf die externe Antenne umzuschalten, verbinde dich per SSH und öffne die Boot-Konfiguration:

```bash
sudo nano /boot/firmware/config.txt
```

Füge am Ende der Datei im Abschnitt `[all]` diese Zeilen ein:

```ini
[all]
# Auf externe Antenne umschalten
dtparam=ant2
```

Starte die Kittyflap danach neu.

⚠️ Prüfe die Antenne und ihren Anschluss, **bevor** du diese Einstellung änderst. Funktioniert die externe Antenne nicht, ist die Kittyflap nach dem Neustart nicht mehr per WLAN erreichbar. Rückgängig machen lässt sich das dann nur mit einem IO-Board, oder du brauchst eine andere, funktionierende Antenne.

**Bezugsquellen**

- Amazon: https://www.amazon.de/Waveshare-Compatible-Raspberry-Supports-Frequency/dp/B08RRX9H2Q/
- BerryBase: https://www.berrybase.de/antennenkit-fuer-raspberry-pi-compute-module-4-5
- Reichelt: https://www.reichelt.de/de/de/shop/produkt/raspberry_pi_-_compute_modul_4_5_antenne_2_4ghz_5_8ghz-290554

Es kommt nur auf den passenden Stecker an - es gibt also sicher noch viele andere Bezugsquellen.

**Ergebnis**

Bei einem ersten Test hat sich die Signalqualität deutlich verbessert. Die Ergebnisse können individuell abweichen.

| | Link Quality | Signal Level |
|---|---|---|
| Vorher | 🟡 53/70 | -57 dBm |
| Nachher | 🟢 60/70 | -50 dBm |

### 2.2 Ich möchte meine Infrarot-Sensoren verbessern
Prüfe bei Problemen zunächst diese Punkte:

- **Lötstellen:** Hier wurden bereits des Öfteren lose Kontakte oder sogenannte kalte Lötstellen festgestellt.
- **Verschmutzung:** Reinige den Sensor.
- **Einbau:** Prüfe, ob der Halter des Sensors richtig eingeklipst und der Sensor nicht verdreht ist. Das gilt insbesondere für den inneren PIR-Sensor: Schon eine leichte Drehung kann zu Problemen führen. Ein Bild des korrekten Einbaus folgt.

[Bild PIR 1]

Ist ein Sensor defekt, müsste der Typ AM312 als Ersatz passen. Bestätigt ist das bisher nicht, siehe [Issue #185](https://github.com/floppyFK/kittyhack/issues/185).

### 2.3 Ständig wird außen Bewegung erkannt / meine Magnete lösen wie von Geisterhand aus
Diese Auslöser sind bisher bekannt:

- Bewegungen in großer Entfernung (z. B. Baum, Äste oder Schaukel in bis zu 10-15 m Entfernung!)
- Wechsel von Sonne und Schatten sowie Reflexionen
- Störeinstrahlung vom WLAN-Modul oder Spannungsschwankungen auf den Sensorleitungen

**Einstellungen, die helfen können**

- **Einstellungen → Allgemein → WLAN Sendeleistung (in dBm):** Verringere den Wert, falls du ihn erhöht hast.
- **Einstellungen → Klappe → Kamera für die Bewegungserkennung verwenden:** Kittyhack nutzt dann das Kamerabild statt des äußeren PIR-Sensors. Das setzt ein gutes eigenes Modell voraus.
- **Einstellungen → Klappe → Äußeren PIR zusätzlich bei kamera-basiertem Eingang verlangen** (seit v3.0.0): Nützlich, wenn die Kamera manchmal eine Katze erkennt, die gar nicht da ist.
- **Einstellungen → Klappe → Entriegeln per Kamera pausieren, wenn niemand hereinkommt** (seit v3.0.4): Pausiert das Entriegeln per Kamera nach mehreren Entriegelungen ohne Durchgang.
- Erlaube den Eingang nur dann für alle Katzen, wenn es nötig ist. Mit dieser Einstellung kann jede vermeintliche Bewegung außen die Klappe entriegeln.

**Sensor abkleben**

Entfernte Bewegungen kann man oft mit Hausmitteln ausblenden. Klebe ein wenig undurchsichtiges Klebeband oder anderes wasserfestes, undurchlässiges Material auf den Sensorbereich, der das Problem verursacht. Im Bild siehst du den Baum (rot eingerahmter Bereich), der sich bei leichtem Wind bewegt und den Sensor auslöst.

[Bild PIR 2]

Durch das Abkleben des oberen Bereichs des äußeren PIR-Sensors wird diese Störquelle „ausgeblendet“. Probiere aus, welchen Bereich du abkleben musst, damit die Katze den Sensor weiterhin auslöst, andere Bewegungen aber nicht.

[Bild PIR 3]

### 2.4 Meine Magnete entriegeln gar nicht mehr
Entweder ist der Magnetschalter selbst oder seine Ansteuerung defekt. Im Wiki steht, wie du die Ursache findest und behebst (Grundkenntnisse in Elektronik vorausgesetzt): [Reparatur von defekter Ansteuerung der Magnetschalter](https://github.com/floppyFK/kittyhack/wiki/Reparatur-von-defekter-Ansteuerung-der-Magnetschalter)
