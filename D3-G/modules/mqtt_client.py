"""Pi 5 MQTT 토픽, 바이너리 조립과 Paho 연결 수명 관리."""

import json
import logging
import re
import threading
from collections import OrderedDict

from .state_manager import StateManager

KINDS = ("frame", "status", "event", "result", "diagram")
PNG_HEADER = b"\x89PNG\r\n\x1a\n"


class Receiver:
    """카메라와 UUID로 두 패킷을 결합하고 최근 QoS 1 재전송을 걸러낸다."""

    def __init__(self, config: dict, state: StateManager, submit):
        self.state = state
        self.submit = submit
        self.max_size = config["max_image_bytes"]
        team = config["team"]
        cameras = (state.camera_a, state.camera_b)
        self.routes = {
            f"{team}/{camera}/{kind}": (camera, kind)
            for camera in cameras
            if camera
            for kind in KINDS
        }
        self.partial = {camera: OrderedDict() for camera in cameras if camera}
        self.seen = {camera: OrderedDict() for camera in cameras if camera}
        self.lock = threading.Lock()
        # 재시작 직후 재전송된 최근 판정도 다시 집계하지 않는다.
        for row in state.store.recent_events():
            camera = state.camera_b if row.get("camera") == "B" else state.camera_a
            uid = row.get("event_id")
            if camera and isinstance(uid, str) and row.get("face_detected") is True:
                if row.get("state") in ("normal", "risk", "fail") or "raw_level" in row:
                    self._remember(camera, "analysis", uid)

    def receive(self, topic: str, payload: bytes) -> None:
        """잘못된 메시지 하나로 Paho의 네트워크 스레드가 종료되지 않도록 한다."""
        if topic not in self.routes:
            return
        camera, kind = self.routes[topic]
        try:
            if kind == "frame":
                if payload.startswith(b"\xff\xd8") and payload.endswith(b"\xff\xd9"):
                    self.state.receive_frame(camera, payload)
                return
            with self.lock:
                if kind == "diagram":
                    if not payload.startswith(PNG_HEADER, 16):
                        raise ValueError("PNG signature")
                    self._pair(camera, payload[:16].hex(), kind, payload[16:])
                    return
                self._receive_json(camera, kind, payload)
        except (ValueError, RecursionError, OverflowError) as error:
            logging.warning("MQTT %s 수신 오류: %s", topic, error)
        except Exception:
            logging.exception("MQTT %s 처리 실패", topic)

    def _receive_json(self, camera, kind, payload):
        message = json.loads(payload.decode("utf-8"))
        if not isinstance(message, dict) or message.get("cam", camera) != camera:
            raise ValueError("JSON object / camera")
        presence = message.get("presence_id")
        if presence is not None and not isinstance(presence, str):
            raise ValueError("presence_id")
        if kind == "result":
            uid = message.get("id")
            if not isinstance(uid, str) or not re.fullmatch("[0-9a-f]{32}", uid):
                raise ValueError("result.id")
            seq = message.get("seq")
            if seq is not None and (type(seq) is not int or seq < 0):
                raise ValueError("result.seq")
            self._pair(camera, uid, kind, message)
        elif kind == "event":
            self._event(camera, message)
        else:
            if type(message.get("online")) is not bool:
                raise ValueError("status.online")
            if (
                message.get("camera") is not None
                and type(message["camera"]) is not bool
            ):
                raise ValueError("status.camera")
            self.state.receive(camera, kind, message)

    def _event(self, camera, message):
        event_id = message.get("id") or message.get("event_id")
        if message.get("kind") not in ("enter", "leave"):
            return
        if event_id is not None and not isinstance(event_id, str):
            raise ValueError("event id")
        if not event_id or ("event", event_id) not in self.seen[camera]:
            self.state.receive(camera, "event", message)
            if event_id:
                self._remember(camera, "event", event_id)

    def _remember(self, camera, kind, uid):
        recent = self.seen[camera]
        recent[kind, uid] = None
        if len(recent) > 1024:
            recent.popitem(last=False)

    def _pair(self, camera, uid, kind, value):
        if ("analysis", uid) in self.seen[camera]:
            return
        pending = self.partial[camera]
        sample = pending.setdefault(uid, {})
        # 초과 이미지는 보관하지 않고 쌍이 완성되면 기존 fail 경로로 보낸다.
        if kind == "diagram" and len(value) > self.max_size:
            value = None
        sample[kind] = value
        if len(pending) > 16:
            pending.popitem(last=False)
            logging.warning("카메라 %s 미완성 샘플 보관 한도 초과", camera)
        if "result" not in sample or "diagram" not in sample:
            return
        del pending[uid]
        result = sample["result"]
        self.submit(
            camera,
            {
                "event_id": uid,
                "seq": result.get("seq"),
                "landmark_score": result.get("landmark_score"),
                "diagram_png": sample["diagram"],
                "presence_id": result.get("presence_id"),
            },
        )
        self._remember(camera, "analysis", uid)


def connect(config: dict, receiver: Receiver, stop: threading.Event):
    """Paho 1.x/2.x 모두 연결 성공 시마다 기존 5개 토픽을 재구독한다."""
    import paho.mqtt.client as mqtt

    team = config["team"]
    options = {"client_id": f"{team}-hub"}
    if hasattr(mqtt, "CallbackAPIVersion"):
        options["callback_api_version"] = mqtt.CallbackAPIVersion.VERSION2
    client = mqtt.Client(**options)
    client.will_set(
        f"{team}/hub/status", '{"online":false,"device_id":"hub"}', qos=1, retain=True
    )

    def connected(c, userdata, flags, rc, properties=None):
        if rc != 0:
            logging.error("MQTT 연결 거절: %s", rc)
            return
        logging.info("MQTT 연결 완료")
        for topic in receiver.routes:
            code, _ = c.subscribe(topic, qos=1)
            if code:
                logging.error("MQTT 구독 실패: %s (%s)", topic, code)

    client.on_connect = connected
    client.on_message = lambda c, userdata, msg: receiver.receive(
        msg.topic, msg.payload
    )
    client.reconnect_delay_set(min_delay=1, max_delay=10)
    return _start_loop(client, config, stop)


def _start_loop(client, config, stop):
    try:
        for attempt in range(1, 6):
            if stop.is_set():
                return None
            try:
                client.connect(config["broker"], config["mqtt_port"], keepalive=20)
                # 1.6은 성공 시 None, 2.x는 MQTT_ERR_SUCCESS를 반환한다.
                if client.loop_start() not in (None, 0):
                    raise RuntimeError("MQTT 루프 시작 실패")
                return client
            except OSError as error:
                logging.warning("MQTT 연결 실패 (%d/5): %s", attempt, error)
                if attempt == 5:
                    raise
                stop.wait(2)
    except BaseException:
        client.disconnect()
        client.loop_stop()
        raise


def disconnect(client, team: str) -> None:
    """루프가 동작할 때 오프라인 상태 발행을 마친 뒤 종료한다."""
    try:
        if client.is_connected():
            info = client.publish(
                f"{team}/hub/status", json.dumps({"online": False}), qos=1, retain=True
            )
            info.wait_for_publish(timeout=1.0)
            if not info.is_published():
                logging.warning("MQTT 종료 상태 발행 확인 시간 초과")
    except (OSError, ValueError, RuntimeError):
        logging.exception("MQTT 종료 상태 발행 실패")
    finally:
        try:
            client.disconnect()
        finally:
            client.loop_stop()
