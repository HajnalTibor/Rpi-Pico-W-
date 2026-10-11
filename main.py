import time
import network
import socket
import _thread
import json

try:
    from machine import WDT
except ImportError:
    WDT = None

import relays
import scheduler


HTTP_MAX_REQUEST = 4096
CLIENT_TIMEOUT_SECONDS = 2

WIFI_CONNECT_TIMEOUT_SECONDS = 12
WIFI_RETRY_SECONDS = 30

# Wi-Fi felépülése után ennyit várunk
# az első NTP kérés előtt.
NTP_START_DELAY_SECONDS = 2


BOOT_TICKS = time.ticks_ms()

wdt = None

_uptime_last_ticks = BOOT_TICKS
_uptime_total_ms = 0


# ============================================================
# ÜZEMIDŐ
# ============================================================

def update_uptime():
    global _uptime_last_ticks
    global _uptime_total_ms

    now = time.ticks_ms()

    delta = time.ticks_diff(
        now,
        _uptime_last_ticks
    )

    if delta > 0:
        _uptime_total_ms += delta

    _uptime_last_ticks = now

    return (
        _uptime_total_ms // 1000
    )


# ============================================================
# WI-FI KONFIGURÁCIÓ
# ============================================================

def read_wifi_config():

    try:
        with open(
            "config.json",
            "r"
        ) as f:
            cfg = json.load(f)

        ssid = cfg.get(
            "ssid",
            ""
        )

        password = cfg.get(
            "password",
            ""
        )

        if not ssid:
            raise ValueError(
                "Hiányzó Wi-Fi SSID."
            )

        return ssid, password

    except Exception as e:

        print(
            "Nem sikerült beolvasni "
            "a config.json-t:",
            e
        )

        return "", ""


wifi_ssid, wifi_pw = (
    read_wifi_config()
)

wlan = network.WLAN(
    network.STA_IF
)

wlan.active(True)


# ============================================================
# WI-FI CSATLAKOZÁS
# ============================================================

def connect_wifi(
    timeout_seconds=
    WIFI_CONNECT_TIMEOUT_SECONDS
):

    if wlan.isconnected():
        return True

    if not wifi_ssid:
        return False

    try:
        wlan.disconnect()
    except Exception:
        pass

    print(
        "Csatlakozás a Wi-Fi hálózathoz..."
    )

    try:
        wlan.connect(
            wifi_ssid,
            wifi_pw
        )

    except Exception as e:

        print(
            "Wi-Fi csatlakozási hiba:",
            e
        )

        return False

    start = time.ticks_ms()

    while not wlan.isconnected():

        if wdt:
            wdt.feed()

        update_uptime()

        if (
            time.ticks_diff(
                time.ticks_ms(),
                start
            )
            >= timeout_seconds * 1000
        ):

            print(
                "Wi-Fi csatlakozási "
                "időtúllépés. "
                "A helyi automatika "
                "tovább fut."
            )

            return False

        time.sleep(0.25)

    print(
        "Sikeres Wi-Fi kapcsolat. "
        "IP cím:",
        wlan.ifconfig()[0]
    )

    return True


# ============================================================
# HTTP SEGÉDFÜGGVÉNYEK
# ============================================================

def send_all(conn, data):

    if isinstance(data, str):
        data = data.encode(
            "utf-8"
        )

    total = 0

    while total < len(data):

        sent = conn.send(
            data[total:]
        )

        if sent is None:
            # Egyes MicroPython
            # socket portok None-t
            # adhatnak sikeres send esetén.
            return

        if sent <= 0:
            raise OSError(
                "Socket küldési hiba"
            )

        total += sent


def send_response(
    conn,
    status="200 OK",
    content_type=
        "text/plain; charset=utf-8",
    body=""
):

    if isinstance(body, str):
        body = body.encode(
            "utf-8"
        )

    header = (
        "HTTP/1.1 {}\r\n"
        "Content-Type: {}\r\n"
        "Content-Length: {}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).format(
        status,
        content_type,
        len(body)
    )

    send_all(
        conn,
        header.encode("utf-8")
    )

    if body:
        send_all(
            conn,
            body
        )


def send_json(
    conn,
    payload,
    status="200 OK"
):

    send_response(
        conn,
        status,
        "application/json; charset=utf-8",
        json.dumps(payload)
    )


# ============================================================
# HTTP KÉRÉS BEOLVASÁSA
# ============================================================

def read_http_request(conn):

    data = b""

    while b"\r\n\r\n" not in data:

        chunk = conn.recv(512)

        if not chunk:
            break

        data += chunk

        if len(data) > HTTP_MAX_REQUEST:
            raise ValueError(
                "HTTP kérés túl nagy."
            )

    if not data:
        return None

    header_end = data.find(
        b"\r\n\r\n"
    )

    if header_end < 0:
        raise ValueError(
            "Hiányos HTTP fejléc."
        )

    header_bytes = data[
        :header_end
    ]

    body = data[
        header_end + 4:
    ]

    header_text = (
        header_bytes.decode(
            "utf-8"
        )
    )

    lines = header_text.split(
        "\r\n"
    )

    request_line = (
        lines[0].split(" ")
    )

    if len(request_line) != 3:
        raise ValueError(
            "Hibás HTTP request line."
        )

    method, target, protocol = (
        request_line
    )

    if not protocol.startswith(
        "HTTP/"
    ):
        raise ValueError(
            "Hibás HTTP protokoll."
        )

    headers = {}

    for line in lines[1:]:

        if ":" in line:

            key, value = line.split(
                ":",
                1
            )

            headers[
                key.strip().lower()
            ] = value.strip()

    content_length = int(
        headers.get(
            "content-length",
            "0"
        ) or "0"
    )

    if (
        content_length < 0
        or content_length
        > HTTP_MAX_REQUEST
    ):
        raise ValueError(
            "Érvénytelen Content-Length."
        )

    while len(body) < content_length:

        chunk = conn.recv(
            min(
                512,
                content_length
                - len(body)
            )
        )

        if not chunk:
            raise ValueError(
                "Hiányos HTTP törzs."
            )

        body += chunk

        if (
            header_end
            + 4
            + len(body)
            > HTTP_MAX_REQUEST
        ):
            raise ValueError(
                "HTTP kérés túl nagy."
            )

    path = target.split(
        "?",
        1
    )[0]

    return {
        "method": method.upper(),
        "target": target,
        "path": path,
        "headers": headers,
        "body": body[
            :content_length
        ]
    }


def parse_json_body(request):

    if not request["body"]:
        return {}

    try:
        return json.loads(
            request["body"].decode(
                "utf-8"
            )
        )

    except Exception:
        raise ValueError(
            "Hibás JSON kérés."
        )


# ============================================================
# STATUS API
# ============================================================

def handle_status(conn):

    runtime = (
        scheduler.get_runtime_status()
    )

    relay_states = (
        relays.get_states()
    )

    active_relays = [
        name
        for name, value
        in relay_states.items()
        if value == 1
    ]

    try:

        if runtime["rtc_valid"]:
            pico_time = (
                scheduler
                .get_local_time_string()
            )
        else:
            pico_time = "--:--:--"

    except Exception:
        pico_time = "--:--:--"

    try:
        uptime = update_uptime()

    except Exception:
        uptime = 0

    status_data = {
        "relays":
            relay_states,

        "config":
            scheduler
            .get_config_snapshot(),

        "pico_time":
            pico_time,

        "is_running":
            runtime["running"],

        "watering_active":
            bool(active_relays),

        "active_relay":
            (
                runtime[
                    "active_relay"
                ]
                or (
                    active_relays[0]
                    if active_relays
                    else None
                )
            ),

        "remaining_seconds":
            runtime[
                "remaining_seconds"
            ],

        "stop_requested":
            runtime[
                "stop_requested"
            ],

        "time_synced":
            runtime[
                "time_synced"
            ],

        "rtc_valid":
            runtime[
                "rtc_valid"
            ],

        "wifi_connected":
            wlan.isconnected(),

        "ip_address":
            (
                wlan.ifconfig()[0]
                if wlan.isconnected()
                else None
            ),

        "uptime_seconds":
            uptime
    }

    send_json(
        conn,
        status_data
    )


# ============================================================
# KÉZI RELÉVEZÉRLÉS
# ============================================================

def handle_relay(
    conn,
    request
):

    data = parse_json_body(
        request
    )

    relay_name = data.get(
        "relay"
    )

    state = data.get(
        "state"
    )

    if state is True:
        action = "on"

    elif state is False:
        action = "off"

    elif state in (
        "on",
        "off"
    ):
        action = state

    else:
        raise ValueError(
            "A state mező "
            "true/false vagy "
            "on/off lehet."
        )

    try:

        scheduler.manual_set_relay(
            relay_name,
            action
        )

    except RuntimeError as e:

        send_json(
            conn,
            {
                "ok": False,
                "error": str(e)
            },
            "409 Conflict"
        )

        return

    send_json(
        conn,
        {
            "ok": True,
            "relays":
                relays.get_states()
        }
    )


# ============================================================
# IDŐZÍTÉS MENTÉSE
# ============================================================

def handle_schedule(
    conn,
    request
):

    data = parse_json_body(
        request
    )

    days = data.get(
        "days",
        []
    )

    active_relays = data.get(
        "active_relays",
        []
    )

    new_config = {
        "enable":
            bool(days)
            and bool(active_relays),

        "days":
            days,

        "start_hour":
            data.get(
                "start_hour",
                8
            ),

        "start_minute":
            data.get(
                "start_minute",
                0
            ),

        "duration_minutes":
            data.get(
                "duration_minutes",
                15
            ),

        "active_relays":
            active_relays
    }

    saved = (
        scheduler.save_config(
            new_config
        )
    )

    send_json(
        conn,
        {
            "ok": True,
            "config": saved
        }
    )


# ============================================================
# HTML KISZOLGÁLÁSA
# ============================================================

def serve_index(conn):

    try:

        with open(
            "index.html",
            "rb"
        ) as f:

            header = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: "
                "text/html; "
                "charset=utf-8\r\n"
                "Cache-Control: "
                "no-cache\r\n"
                "Connection: "
                "close\r\n"
                "\r\n"
            )

            send_all(
                conn,
                header
            )

            while True:

                chunk = f.read(
                    512
                )

                if not chunk:
                    break

                send_all(
                    conn,
                    chunk
                )

    except Exception as e:

        print(
            "Hiba HTML küldésekor:",
            e
        )

        send_response(
            conn,
            "500 Internal Server Error",
            body=
                "HTML betöltési hiba"
        )


# ============================================================
# ROUTING
# ============================================================

def route_request(
    conn,
    request
):

    method = request["method"]
    path = request["path"]

    if (
        method == "GET"
        and path == "/favicon.ico"
    ):

        send_response(
            conn,
            "404 Not Found"
        )

        return

    if (
        method == "GET"
        and path == "/status"
    ):

        handle_status(conn)
        return

    if (
        method == "POST"
        and path == "/api/stop"
    ):

        scheduler.stop_irrigation()

        send_json(
            conn,
            {
                "ok":
                    not relays.any_on(),

                "relays":
                    relays.get_states()
            }
        )

        return

    if (
        method == "POST"
        and path == "/api/relay"
    ):

        handle_relay(
            conn,
            request
        )

        return

    if (
        method == "POST"
        and path == "/api/schedule"
    ):

        handle_schedule(
            conn,
            request
        )

        return

    if (
        method == "GET"
        and path == "/"
    ):

        serve_index(conn)
        return

    # Ismert API végpont,
    # de rossz HTTP metódussal.
    if path in (
        "/api/stop",
        "/api/relay",
        "/api/schedule"
    ):

        send_json(
            conn,
            {
                "ok": False,
                "error":
                    "Method Not Allowed"
            },
            "405 Method Not Allowed"
        )

        return

    send_json(
        conn,
        {
            "ok": False,
            "error": "Not Found"
        },
        "404 Not Found"
    )


# ============================================================
# INDULÁS
# ============================================================

# Biztonsági állapot:
# induláskor minden relé kikapcsolva.
relays.all_off()

# Elmentett időzítés betöltése.
scheduler.load_config()

# Scheduler háttérszál indítása.
_thread.start_new_thread(
    scheduler.start_loop,
    ()
)


# ============================================================
# ELSŐ WI-FI + NTP KAPCSOLAT
# ============================================================

if connect_wifi():

    # A Wi-Fi már csatlakozott,
    # de adunk egy kis időt,
    # hogy a hálózat / DNS stabilizálódjon.
    time.sleep(
        NTP_START_DELAY_SECONDS
    )

    scheduler.sync_time()

else:

    print(
        "A webes felület jelenleg "
        "nem érhető el, "
        "az automatika tovább fut, "
        "ha az RTC érvényes."
    )


# ============================================================
# WEBSZERVER
# ============================================================

s = socket.socket(
    socket.AF_INET,
    socket.SOCK_STREAM
)

s.setsockopt(
    socket.SOL_SOCKET,
    socket.SO_REUSEADDR,
    1
)

s.bind(
    ("", 80)
)

s.listen(5)

try:
    s.settimeout(1)
except Exception:
    pass

print(
    "Webszerver elindult..."
)


# ============================================================
# WATCHDOG
# ============================================================

if WDT is not None:

    try:

        wdt = WDT(
            timeout=8000
        )

        print(
            "Watchdog engedélyezve."
        )

    except Exception as e:

        print(
            "Watchdog nem indítható:",
            e
        )


last_wifi_retry = (
    time.ticks_ms()
)


# ============================================================
# FŐ CIKLUS
# ============================================================

while True:

    update_uptime()

    if wdt:
        wdt.feed()

    # --------------------------------------------------------
    # Wi-Fi újracsatlakozás
    # --------------------------------------------------------

    if not wlan.isconnected():

        now_ticks = (
            time.ticks_ms()
        )

        if (
            time.ticks_diff(
                now_ticks,
                last_wifi_retry
            )
            >= WIFI_RETRY_SECONDS
            * 1000
        ):

            last_wifi_retry = (
                now_ticks
            )

            if connect_wifi():

                # Újracsatlakozás után
                # rövid stabilizáció.
                time.sleep(
                    NTP_START_DELAY_SECONDS
                )

                scheduler.sync_time()

    # --------------------------------------------------------
    # HTTP kliens kezelése
    # --------------------------------------------------------

    conn = None

    try:

        try:

            conn, addr = (
                s.accept()
            )

        except OSError:

            # Listen timeout.
            # Erre azért van szükség,
            # hogy a watchdog és
            # Wi-Fi karbantartás
            # rendszeresen futhasson.
            continue

        try:
            conn.settimeout(
                CLIENT_TIMEOUT_SECONDS
            )

        except Exception:
            pass

        request = (
            read_http_request(
                conn
            )
        )

        if request is None:
            continue

        try:

            route_request(
                conn,
                request
            )

        except ValueError as e:

            send_json(
                conn,
                {
                    "ok": False,
                    "error": str(e)
                },
                "400 Bad Request"
            )

        except Exception as e:

            print(
                "Kérés feldolgozási hiba:",
                e
            )

            # Biztonsági okból
            # váratlan vezérlési hibánál
            # minden relé OFF.
            relays.all_off()

            send_json(
                conn,
                {
                    "ok": False,
                    "error":
                        "Internal Server Error"
                },
                "500 Internal Server Error"
            )

    except Exception as e:

        print(
            "Szerver hiba:",
            e
        )

    finally:

        if conn is not None:

            try:
                conn.close()

            except Exception:
                pass