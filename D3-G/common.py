"""D3-G shared configuration and MQTT helpers for Two_Face."""
import json
import time
from pathlib import Path

import paho.mqtt.client as mqtt

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
TEAM = CONFIG.get("team", "twoface")


def topic(device, kind):
    return f"{TEAM}/{device}/{kind}"


def pack(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def unpack(payload):
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def connect(name, on_message, subscriptions, will=None):
    """Connect with auto reconnect and paho-mqtt 1.x/2.x callback compatibility."""
    host = CONFIG["broker"]
    port = int(CONFIG.get("mqtt_port", 1883))
    client_id = f"{TEAM}-{name}"
    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id=client_id)
    except AttributeError:
        client = mqtt.Client(client_id=client_id)
    if will:
        client.will_set(will[0], pack(will[1]), qos=1, retain=True)

    def connected(c, userdata, flags, rc):
        if rc == 0:
            print(f"[MQTT] connected to {host}:{port}")
            for subscription in subscriptions:
                c.subscribe(subscription, qos=1)
        else:
            print(f"[MQTT] connection refused: {rc}")

    client.on_connect = connected
    client.on_message = lambda c, userdata, message: on_message(message.topic, message.payload)
    client.reconnect_delay_set(min_delay=1, max_delay=10)
    for attempt in range(1, 6):
        try:
            client.connect(host, port, keepalive=20)
            break
        except OSError as error:
            print(f"[MQTT] {host}:{port}: {error} ({attempt}/5)")
            time.sleep(2)
    else:
        raise SystemExit("MQTT broker에 연결하지 못했습니다. D3-G Mosquitto와 config.json을 확인하세요.")
    client.loop_start()
    return client
