import ntptime
import time
import json
import os
import _thread
import relays

SCHEDULE_FILE = "schedule.json"
TEMP_SCHEDULE_FILE = "schedule.tmp"
MAX_DURATION_MINUTES = 120

# Sikeres NTP szinkron után 24 óránként újraszinkronizálunk.
NTP_RESYNC_SECONDS = 24 * 60 * 60

# Ha az NTP sikertelen, 30 másodperc múlva újrapróbáljuk.
NTP_RETRY_SECONDS = 30

DEFAULT_CONFIG = {
    "enable": False,
    "days": [],
    "start_hour": 8,
    "start_minute": 0,
    "duration_minutes": 15,
    "active_relays": []
}

_config_lock = _thread.allocate_lock()
_state_lock = _thread.allocate_lock()

current_config = None
is_running = False
stop_requested = False
last_run_id = None
active_relay = None
cycle_end_epoch = None
cycle_started_epoch = None

time_synced = False
last_ntp_sync_epoch = None

# FONTOS:
# Az NTP újrapróbálkozását nem az RTC alapján mérjük,
# hanem a monotonic ticks_ms() órával.
last_ntp_attempt_ticks = None


def _default_config():
    return {
        "enable": False,
        "days": [],
        "start_hour": 8,
        "start_minute": 0,
        "duration_minutes": 15,
        "active_relays": []
    }


def validate_config(data):
    if not isinstance(data, dict):
        raise ValueError("A konfigurációnak objektumnak kell lennie.")

    days = data.get("days", [])
    active_relays = data.get("active_relays", [])

    if not isinstance(days, list):
        raise ValueError("A days mező listának kell lennie.")

    if not isinstance(active_relays, list):
        raise ValueError("Az active_relays mező listának kell lennie.")

    try:
        hour = int(data.get("start_hour", 8))
        minute = int(data.get("start_minute", 0))
        duration = int(data.get("duration_minutes", 15))
        normalized_days = [int(day) for day in days]
    except (ValueError, TypeError):
        raise ValueError("Hibás numerikus beállítás.")

    if not 0 <= hour <= 23:
        raise ValueError(
            "A kezdési óra 0 és 23 közötti lehet."
        )

    if not 0 <= minute <= 59:
        raise ValueError(
            "A kezdési perc 0 és 59 közötti lehet."
        )

    if not 1 <= duration <= MAX_DURATION_MINUTES:
        raise ValueError(
            "Az időtartam 1 és {} perc közötti lehet.".format(
                MAX_DURATION_MINUTES
            )
        )

    for day in normalized_days:
        if day < 0 or day > 6:
            raise ValueError(
                "Érvénytelen nap: {}".format(day)
            )

    # Duplikátumok eltávolítása, sorrend megtartásával.
    clean_days = []

    for day in normalized_days:
        if day not in clean_days:
            clean_days.append(day)

    clean_relays = []

    for relay_name in active_relays:
        relays.validate_relay_name(relay_name)

        if relay_name not in clean_relays:
            clean_relays.append(relay_name)

    enabled = (
        bool(data.get("enable", False))
        and bool(clean_days)
        and bool(clean_relays)
    )

    return {
        "enable": enabled,
        "days": clean_days,
        "start_hour": hour,
        "start_minute": minute,
        "duration_minutes": duration,
        "active_relays": clean_relays
    }


def _atomic_write_json(path, temp_path, data):
    with open(temp_path, "w") as f:
        json.dump(data, f)

        try:
            f.flush()
        except AttributeError:
            pass

    # Ha van os.replace(), azt használjuk.
    if hasattr(os, "replace"):
        os.replace(temp_path, path)
        return

    try:
        os.rename(temp_path, path)

    except OSError:
        # Egyes MicroPython fájlrendszereken
        # a rename nem ír felül meglévő fájlt.
        try:
            os.remove(path)
        except OSError:
            pass

        os.rename(temp_path, path)


def save_config(data):
    global current_config

    validated = validate_config(data)

    _atomic_write_json(
        SCHEDULE_FILE,
        TEMP_SCHEDULE_FILE,
        validated
    )

    _config_lock.acquire()

    try:
        current_config = validated

    finally:
        _config_lock.release()

    print("Beállítások elmentve!")

    return validated


def load_config():
    global current_config

    try:
        with open(SCHEDULE_FILE, "r") as f:
            loaded = json.load(f)

        validated = validate_config(loaded)

    except (OSError, ValueError, TypeError) as e:
        print(
            "Hibás vagy hiányzó schedule.json, "
            "alapértékek betöltése:",
            e
        )

        validated = _default_config()

        try:
            _atomic_write_json(
                SCHEDULE_FILE,
                TEMP_SCHEDULE_FILE,
                validated
            )

        except Exception as save_error:
            print(
                "Az alapbeállítások mentése sikertelen:",
                save_error
            )

    _config_lock.acquire()

    try:
        current_config = validated

    finally:
        _config_lock.release()

    return get_config_snapshot()


def get_config_snapshot():
    _config_lock.acquire()

    try:
        config = (
            current_config
            if current_config is not None
            else _default_config()
        )

        return {
            "enable": bool(
                config.get("enable", False)
            ),
            "days": list(
                config.get("days", [])
            ),
            "start_hour": int(
                config.get("start_hour", 8)
            ),
            "start_minute": int(
                config.get("start_minute", 0)
            ),
            "duration_minutes": int(
                config.get("duration_minutes", 15)
            ),
            "active_relays": list(
                config.get("active_relays", [])
            )
        }

    finally:
        _config_lock.release()


def _rtc_looks_valid():
    try:
        return time.localtime()[0] >= 2024

    except Exception:
        return False


# ============================================================
# NTP IDŐSZINKRONIZÁLÁS
# ============================================================

def sync_time():
    global time_synced
    global last_ntp_sync_epoch
    global last_ntp_attempt_ticks

    # Az újrapróbálkozás időzítését nem az RTC alapján
    # tároljuk, hanem monotonic idővel.
    last_ntp_attempt_ticks = time.ticks_ms()

    try:
        print("NTP időszinkronizálás...")

        # Az RTC-t UTC időre állítja.
        ntptime.settime()

        now = time.time()

        time_synced = True
        last_ntp_sync_epoch = now

        print(
            "Idő sikeresen szinkronizálva "
            "az NTP szerverrel!"
        )

        return True

    except Exception as e:
        # Ha ebben a boot ciklusban még nem volt
        # sikeres NTP szinkron, ezt jelezzük.
        if last_ntp_sync_epoch is None:
            time_synced = False

        print(
            "Hiba az NTP időszinkronizálásakor:",
            e
        )

        return False


def maybe_sync_time():
    """
    NTP karbantartás.

    - Ha még nem volt sikeres szinkron:
      NTP_RETRY_SECONDS időközönként újrapróbáljuk.

    - Ha már volt sikeres szinkron:
      NTP_RESYNC_SECONDS után újraszinkronizáljuk.

    Az első esetben szándékosan nem time.time()-ot
    használunk az újrapróbálkozás mérésére, mert az RTC
    hidegindításkor még érvénytelen lehet.
    """

    if last_ntp_sync_epoch is None:

        # Ha még egyáltalán nem próbáltuk,
        # azonnal próbáljuk meg.
        if last_ntp_attempt_ticks is None:
            return sync_time()

        elapsed_ms = time.ticks_diff(
            time.ticks_ms(),
            last_ntp_attempt_ticks
        )

        if elapsed_ms >= NTP_RETRY_SECONDS * 1000:
            return sync_time()

        return False

    # Már volt sikeres NTP szinkron.
    try:
        now = time.time()

    except Exception:
        return False

    if (
        now - last_ntp_sync_epoch
        >= NTP_RESYNC_SECONDS
    ):
        return sync_time()

    return False


# ============================================================
# MAGYARORSZÁGI HELYI IDŐ / EU NYÁRI IDŐSZÁMÍTÁS
# ============================================================

def _last_sunday(year, month):
    if month == 12:
        next_month = (year + 1, 1)
    else:
        next_month = (year, month + 1)

    first_next = time.mktime(
        (
            next_month[0],
            next_month[1],
            1,
            0,
            0,
            0,
            0,
            0
        )
    )

    last_day_epoch = (
        first_next - 24 * 60 * 60
    )

    last_day = time.localtime(
        last_day_epoch
    )

    # weekday:
    # hétfő = 0
    # ...
    # vasárnap = 6
    return (
        last_day[2]
        - ((last_day[6] + 1) % 7)
    )


def _is_eu_dst_utc(utc_epoch):
    """
    EU nyári időszámítás:

    március utolsó vasárnap 01:00 UTC
    ->
    október utolsó vasárnap 01:00 UTC
    """

    utc = time.localtime(utc_epoch)
    year = utc[0]

    march_day = _last_sunday(
        year,
        3
    )

    october_day = _last_sunday(
        year,
        10
    )

    dst_start = time.mktime(
        (
            year,
            3,
            march_day,
            1,
            0,
            0,
            0,
            0
        )
    )

    dst_end = time.mktime(
        (
            year,
            10,
            october_day,
            1,
            0,
            0,
            0,
            0
        )
    )

    return (
        dst_start
        <= utc_epoch
        < dst_end
    )


def get_local_epoch():
    utc_epoch = time.time()

    if _is_eu_dst_utc(utc_epoch):
        offset = 7200
    else:
        offset = 3600

    return utc_epoch + offset


def get_local_time():
    return time.localtime(
        get_local_epoch()
    )


def get_local_time_string():
    now = get_local_time()

    return "{:02d}:{:02d}:{:02d}".format(
        now[3],
        now[4],
        now[5]
    )


# ============================================================
# RELÉ / ÖNTÖZÉS VEZÉRLÉS
# ============================================================

def stop_irrigation():
    """
    Valódi vészleállítás:
    automata és kézi állapotban is
    azonnal mindent lekapcsol.
    """

    global stop_requested

    _state_lock.acquire()

    try:
        stop_requested = True

    finally:
        _state_lock.release()

    relays.all_off()

    print(
        "VÉSZLEÁLLÍTÁS: "
        "minden relé kikapcsolva."
    )


def manual_set_relay(
    relay_name,
    state
):
    """
    Kézi vezérlés.

    Automata ciklus alatt
    ON nem engedélyezett.
    """

    relays.validate_relay_name(
        relay_name
    )

    if state not in ("on", "off"):
        raise ValueError(
            "Az állapot csak 'on' "
            "vagy 'off' lehet."
        )

    if is_running:

        if state == "off":
            # Ha a felhasználó leveszi
            # az aktív zónát,
            # az egész automata ciklust
            # leállítjuk.
            stop_irrigation()
            return

        raise RuntimeError(
            "Automata öntözés közben "
            "nem kapcsolható be másik kör."
        )

    if state == "on":
        relays.activate_exclusive(
            relay_name
        )

    else:
        relays.set_relay(
            relay_name,
            "off"
        )


def _run_irrigation_cycle(config):
    global is_running
    global stop_requested
    global active_relay
    global cycle_end_epoch
    global cycle_started_epoch

    # Futtatás közben már ne változzon
    # a konfiguráció.
    config = validate_config(config)

    duration_sec = (
        config["duration_minutes"] * 60
    )

    _state_lock.acquire()

    try:
        is_running = True
        stop_requested = False
        active_relay = None
        cycle_started_epoch = time.time()
        cycle_end_epoch = None

    finally:
        _state_lock.release()

    print(
        "=== ÖNTÖZÉSI CIKLUS ELINDULT ==="
    )

    try:

        for relay_name in config[
            "active_relays"
        ]:

            if stop_requested:
                break

            print(
                "-> {} indítása...".format(
                    relay_name
                )
            )

            relays.activate_exclusive(
                relay_name
            )

            _state_lock.acquire()

            try:
                active_relay = relay_name
                cycle_end_epoch = (
                    time.time()
                    + duration_sec
                )

            finally:
                _state_lock.release()

            while True:

                if stop_requested:
                    print(
                        "-> Automatika "
                        "megszakítva kézzel!"
                    )
                    break

                remaining = (
                    cycle_end_epoch
                    - time.time()
                )

                if remaining <= 0:
                    break

                # Gyors vészleállítás,
                # fölösleges CPU-pörgetés nélkül.
                time.sleep(0.25)

            relays.set_relay(
                relay_name,
                "off"
            )

            print(
                "-> {} leállítva.".format(
                    relay_name
                )
            )

            _state_lock.acquire()

            try:
                active_relay = None
                cycle_end_epoch = None

            finally:
                _state_lock.release()

            if stop_requested:
                break

    finally:

        # Ez akkor is lefut,
        # ha váratlan exception történik.
        relays.all_off()

        _state_lock.acquire()

        try:
            is_running = False
            stop_requested = False
            active_relay = None
            cycle_end_epoch = None
            cycle_started_epoch = None

        finally:
            _state_lock.release()

        print(
            "=== ÖNTÖZÉSI CIKLUS "
            "BEFEJEZŐDÖTT ==="
        )


def get_runtime_status():
    remaining = 0
    end_epoch = cycle_end_epoch

    if (
        is_running
        and end_epoch is not None
    ):

        try:
            remaining = max(
                0,
                int(
                    end_epoch
                    - time.time()
                )
            )

        except Exception:
            remaining = 0

    return {
        "running": bool(is_running),
        "stop_requested": bool(
            stop_requested
        ),
        "active_relay": active_relay,
        "remaining_seconds": remaining,
        "time_synced": bool(
            time_synced
        ),
        "rtc_valid": bool(
            _rtc_looks_valid()
        ),
        "last_ntp_sync":
            last_ntp_sync_epoch
    }


# ============================================================
# HÁTTÉR IDŐZÍTŐ
# ============================================================

def start_loop():
    global last_run_id

    print(
        "Időzítő háttérfolyamat elindult..."
    )

    load_config()

    while True:

        try:
            # NTP szinkronizáció és
            # automatikus újrapróbálkozás.
            maybe_sync_time()

            config = get_config_snapshot()

            # Érvénytelen RTC-vel nem indítunk
            # automatikus öntözést.
            if (
                config["enable"]
                and not is_running
                and _rtc_looks_valid()
            ):

                now = get_local_time()

                cur_day = now[6]
                cur_hour = now[3]
                cur_min = now[4]

                # Dátumot is tartalmaz.
                # A következő héten újra
                # el fog indulni ugyanabban
                # az időpontban.
                current_run_id = (
                    now[0],
                    now[1],
                    now[2],
                    cur_hour,
                    cur_min
                )

                if (
                    cur_day
                    in config["days"]
                    and cur_hour
                    == config["start_hour"]
                    and cur_min
                    == config["start_minute"]
                    and last_run_id
                    != current_run_id
                ):

                    last_run_id = (
                        current_run_id
                    )

                    _run_irrigation_cycle(
                        config
                    )

        except Exception as e:

            print(
                "Hiba az időzítő ciklusban:",
                e
            )

            # Scheduler-hibánál
            # fail-safe lekapcsolás.
            relays.all_off()

        time.sleep(1)