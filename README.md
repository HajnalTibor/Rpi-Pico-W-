# Raspberry Pi Pico W öntözésvezérlő

Raspberry Pi Pico W alapú, Wi-Fi hálózaton keresztül vezérelhető automata öntözőrendszer.

A program MicroPythonban készült. A Pico W egy helyi webszervert futtat, így az öntözőkörök böngészőből kapcsolhatók, illetve heti időzítés is beállítható.

## Funkciók

- 8 különálló relé vezérlése
- kézi relévezérlés böngészőből
- automatikus öntözési időzítés
- a hét napjainak kiválasztása
- kezdési időpont beállítása
- öntözési idő megadása
- több öntözőkör egymás utáni működtetése
- aktuális aktív kör kijelzése
- hátralévő öntözési idő kijelzése
- vészleállítás
- Wi-Fi kapcsolat állapotának kijelzése
- NTP alapú időszinkronizálás
- automatikus NTP újrapróbálkozás
- watchdog használata
- a beállítások mentése a Pico fájlrendszerére

## Hardver

A projekthez szükséges főbb eszközök:

- Raspberry Pi Pico W
- 8 csatornás relémodul
- megfelelő tápellátás
- az öntözőrendszerhez tartozó mágnesszelepek vagy egyéb kapcsolt eszközök

A relék GPIO lábkiosztása a `relays.py` fájlban található.

## Fájlok

```text
/
├── main.py
├── relays.py
├── scheduler.py
├── index.html
├── schedule.json
└── config.json
