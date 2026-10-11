from machine import Pin
import _thread

# Waveshare Pico-Relay-B: CH1..CH8 -> GP21..GP14
RELAY_PINS = {
    "relay1": 21,
    "relay2": 20,
    "relay3": 19,
    "relay4": 18,
    "relay5": 17,
    "relay6": 16,
    "relay7": 15,
    "relay8": 14,
}

_lock = _thread.allocate_lock()


def _make_output(pin_number):
    """A relé már létrehozáskor OFF állapotba kerüljön, ha a port támogatja."""
    try:
        return Pin(pin_number, Pin.OUT, value=0)
    except TypeError:
        pin = Pin(pin_number, Pin.OUT)
        pin.value(0)
        return pin


relays = {name: _make_output(pin) for name, pin in RELAY_PINS.items()}


def _normalize_state(state):
    if state in ("on", True, 1):
        return 1
    if state in ("off", False, 0):
        return 0
    raise ValueError("Érvénytelen reléállapot: {}".format(state))


def validate_relay_name(relay_name):
    if relay_name not in relays:
        raise ValueError("Ismeretlen relé: {}".format(relay_name))


def _all_off_unlocked():
    for relay in relays.values():
        relay.value(0)


def all_off():
    """Fail-safe: minden relét azonnal kikapcsol."""
    _lock.acquire()
    try:
        _all_off_unlocked()
    finally:
        _lock.release()
    print("-> MINDEN RELÉ KIKAPCSOLVA")


def set_relay(relay_name, state):
    """Egy relé be-/kikapcsolása validációval."""
    validate_relay_name(relay_name)
    value = _normalize_state(state)

    _lock.acquire()
    try:
        relays[relay_name].value(value)
    finally:
        _lock.release()

    print("-> {} {}".format(relay_name, "BEKAPCSOLVA" if value else "KIKAPCSOLVA"))


def activate_exclusive(relay_name):
    """Öntözéshez: egyszerre legfeljebb egy relé lehet aktív."""
    validate_relay_name(relay_name)

    _lock.acquire()
    try:
        _all_off_unlocked()
        relays[relay_name].value(1)
    finally:
        _lock.release()

    print("-> {} BEKAPCSOLVA (EXKLUZÍV)".format(relay_name))


def get_states():
    _lock.acquire()
    try:
        return {name: pin.value() for name, pin in relays.items()}
    finally:
        _lock.release()


def get_active_relays():
    states = get_states()
    return [name for name, value in states.items() if value == 1]


def any_on():
    _lock.acquire()
    try:
        return any(pin.value() == 1 for pin in relays.values())
    finally:
        _lock.release()


# Importáláskor is garantáljuk a biztonságos alapállapotot.
all_off()
