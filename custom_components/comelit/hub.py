"""Platform for sensor integration."""

import json
import logging
from threading import Event, Thread

from homeassistant.components.climate import HVACMode
from homeassistant.const import (
    STATE_CLOSED,
    STATE_CLOSING,
    STATE_OFF,
    STATE_ON,
    STATE_OPEN,
    STATE_OPENING,
    STATE_UNKNOWN,
)
import paho.mqtt.client as mqtt

from .climate import ComelitClimate
from .cover import ComelitCover
from .light import ComelitLight
from .scene import ComelitScenario
from .select import ComelitClimateSelect
from .sensor import HumiditySensor, PowerSensor, TemperatureSensor
from .switch import ComelitSwitch

_LOGGER = logging.getLogger(__name__)

COMELIT_HUB_COMPONENTS = [
    "climate",
    "light",
    "sensor",
    "switch",
]


class RequestType:
    STATUS = 0
    LIGHT = 1
    AUTOMATION = 1
    TEMPERATURE = 1
    COVER = 1
    SCENARIO = 1
    ANNOUNCE = 13
    LOGIN = 5
    PARAMETERS = 8


class HubFields:
    TOKEN = "sessiontoken"
    TEMPERATURE = "temperatura"
    TARGET_TEMPERATURE = "soglia_attiva"
    HUMIDITY = "umidita"
    DESCRIPTION = "descrizione"
    INSTANT_POWER = "instant_power"
    ID = "id"
    PRODUCTION = "prod"
    ELEMENTS = "elements"
    COVER_STATUS = "open_status"
    STATUS = "status"
    DATA = "data"
    PARAMETER_NAME = "param_name"
    PARAMETER_VALUE = "param_value"
    SUB_TYPE = "sub_type"
    WINTER_SEASON = "est_inv"


class HubClasses:
    LOGICAL = "GEN#PL"
    AUTOMATION = "DOM#AU"
    LIGHT = "DOM#LT"
    FTV = "DOM#CN"
    POWER_CONSUMPTION = "DOM#CN"
    LOAD = "DOM#LC"
    TEMPERATURE = "DOM#CL"
    COVER = "DOM#BL"
    SCENARIO = "GEN#SC"
    OTHER = "DOM#LD"


# Publish message to mqtt
def publish(client, topic, agent_id, sequence_id, sessiontoken, data):
    try:
        data["seq_id"] = sequence_id
        data["agent_id"] = agent_id
        data["sessiontoken"] = sessiontoken
        json_data = json.dumps(data)
        client.publish(topic, json_data)
        client.hub.sequence_id = client.hub.sequence_id + 1
    except Exception as e:
        _LOGGER.exception("Error publishing message %s", e)


def on_message_callback(client, userdata, message):
    if client.hub._stopping.is_set():
        return
    js = str(message.payload.decode("utf-8"))
    payload = json.loads(js)
    client.hub.dispatch(payload)


def connect_callback(client, userdata, flags, rc):
    if client.hub._stopping.is_set():
        return
    try:
        client.subscribe(client.hub.topic_tx)
        client.hub.announce()
        _LOGGER.info("connected to hub")
    except Exception as e:
        _LOGGER.exception(e)


def disconnect_callback(client, userdata, rc):
    if client.hub._stopping.is_set():
        _LOGGER.debug("disconnected from hub during shutdown")
    else:
        _LOGGER.warning("disconnected from hub")


# Manage lights, switch and covers
class CommandHub:
    def __init__(self, hub):
        self._hub = hub

    def on(self, req_type, id, brightness=None, color=None):
        try:
            if brightness is None and color is None:
                act_params = [1]
                act_type = 0
            elif color is not None:
                act_type = 15
                act_params = [*color, brightness]
            else:
                if req_type is not RequestType.LIGHT:
                    _LOGGER.error(f"Requested brightness change for a {req_type}!?")
                act_params = [brightness, -1]
                act_type = 11

            req = {
                "req_type": req_type,
                "req_sub_type": 3,
                "obj_id": id,
                "act_type": act_type,
                "act_params": act_params,
            }
            self._hub.publish(req)
        except Exception as e:
            _LOGGER.exception("Error opening %s", e)

    def off(self, req_type, id):
        try:
            req = {
                "req_type": req_type,
                "req_sub_type": 3,
                "obj_id": id,
                "act_type": 0,
                "act_params": [0],
            }
            self._hub.publish(req)
        except Exception as e:
            _LOGGER.exception("Error closing %s", e)

    def light_on(self, id, brightness=None, color=None):
        self.on(RequestType.LIGHT, id, brightness, color)

    def light_off(self, id):
        self.off(RequestType.LIGHT, id)

    def switch_on(self, id):
        self.on(RequestType.AUTOMATION, id)

    def switch_off(self, id):
        self.off(RequestType.AUTOMATION, id)

    def cover_up(self, id):
        self.on(RequestType.COVER, id)

    def cover_position(self, id, position):
        try:
            _LOGGER.info(f"Setting cover {id} to position {position}")
            req = {
                "req_type": RequestType.COVER,
                "req_sub_type": 3,
                "obj_id": id,
                "act_type": 52,
                "act_params": [int(position * 255 / 100)],
            }
            self._hub.publish(req)
        except Exception as e:
            _LOGGER.exception("Error setting position %s", e)

    def cover_down(self, id):
        self.off(RequestType.COVER, id)

    def climate_set_temperature(self, id, temperature):
        try:
            _LOGGER.info(f"Setting climate {id} to temperature {temperature}")
            req = {
                "req_type": RequestType.TEMPERATURE,
                "req_sub_type": 3,
                "obj_id": id,
                "act_type": 2,
                "act_params": [int(temperature * 10)],
            }
            self._hub.publish(req)
        except Exception as e:
            _LOGGER.exception("Error setting temperature %s", e)

    def climate_set_state(self, id, state):
        try:
            _LOGGER.info(f"Setting climate {id} to state {state}")
            if state == HVACMode.HEAT:
                act_type = 4
                act_params = [1]
            elif state == HVACMode.COOL:
                act_type = 4
                act_params = [0]
            # OFF
            else:
                act_type = 0
                act_params = [0]
            req = {
                "req_type": RequestType.TEMPERATURE,
                "req_sub_type": 3,
                "obj_id": id,
                "act_type": act_type,
                "act_params": act_params,
            }
            self._hub.publish(req)
        except Exception as e:
            _LOGGER.exception("Error setting climate state %s", e)

    def climate_set_auto_man(self, id, mode):
        """Set Comelit thermostat AUTO (1) or MANUAL (2)."""
        if mode not in (1, 2):
            raise ValueError(f"Unsupported Comelit thermostat mode: {mode}")
        self._hub.publish(
            {
                "req_type": RequestType.TEMPERATURE,
                "req_sub_type": 3,
                "obj_id": id,
                "act_type": 13,
                "act_params": [mode],
            }
        )


# Manage scenario
class SceneHub:
    def __init__(self, hub):
        self._hub = hub

    def activate(self, id):
        _LOGGER.info("SCENE %s", id)
        try:
            req = {
                "req_type": RequestType.SCENARIO,
                "req_sub_type": 3,
                "obj_id": id,
                "act_type": 1000,
                "act_params": [],
            }
            self._hub.publish(req)
        except Exception as e:
            _LOGGER.exception("Error activating the scenario %s", e)


class ComelitHub:
    def __init__(
        self,
        client_name,
        hub_serial,
        hub_host,
        mqtt_port,
        mqtt_user,
        mqtt_password,
        hub_user,
        hub_password,
        scan_interval,
    ):
        """Initialize the sensor."""
        self._stopping = Event()
        self.sensors = {}
        self.climates = {}
        self.climate_selects = {}
        self.select_add_entities = None
        self.hass = None
        self.lights = {}
        self.covers = {}
        self.scenes = {}
        self.switches = {}
        self.client_name = client_name
        self.sequence_id = 1
        self.agent_id = 10
        self.sessiontoken = ""
        self.hub_serial = hub_serial
        self.hub_host = hub_host
        self.mqtt_user = mqtt_user
        self.mqtt_port = mqtt_port
        self.hub_user = hub_user
        self.hub_password = hub_password
        self.mqtt_password = mqtt_password
        self._scan_interval = scan_interval
        self._vedo = None
        self._vip = None
        self._music = None
        self.client = mqtt.Client(client_id=client_name)
        _LOGGER.info(
            "{0} {1}:{2} {3}".format(
                "Starting Comelit Hub integration", hub_host, mqtt_port, hub_serial
            )
        )
        self.topic_rx = "{0}/{1}/{2}/{3}".format("HSrv", hub_serial, "rx", client_name)
        self.topic_tx = "{0}/{1}/{2}/{3}".format("HSrv", hub_serial, "tx", client_name)
        self.client.hub = self

        self.client.on_message = on_message_callback
        self.client.on_connect = connect_callback
        self.client.on_disconnect = disconnect_callback
        self.client.username_pw_set(mqtt_user, mqtt_password)
        self.client.connect(hub_host, mqtt_port, 45)
        self.status_thread = StatusUpdater("Thread#1", self._scan_interval, self)

    def start(self):

        self.client.loop_start()
        self.status_thread.start()

    def stop(self):
        """Stop polling and MQTT from an executor, while the HA loop is alive."""
        if self._stopping.is_set():
            return
        self._stopping.set()
        self.status_thread.stop()
        try:
            self.client.disconnect()
        finally:
            try:
                # This waits for any MQTT callback already in progress to finish.
                self.client.loop_stop()
            finally:
                if self.status_thread.is_alive():
                    self.status_thread.join()

    def dispatch(self, payload):
        if self._stopping.is_set():
            return
        try:
            req_type = payload["req_type"]

            options = {
                RequestType.ANNOUNCE: self.manage_announce,
                RequestType.LOGIN: self.token,
                RequestType.STATUS: self.status,
                RequestType.PARAMETERS: self.parse_parameters,
            }

            # discard unrecognized types
            if req_type in options:
                options[req_type](payload)
        except Exception as e:
            _LOGGER.exception("Error dispatching %s: %s", payload, e)

    def manage_announce(self, payload):
        self.agent_id = payload["out_data"][0]["agent_id"]
        _LOGGER.debug("Announce. Agent id is %s", self.agent_id)
        req = {
            "req_type": RequestType.LOGIN,
            "req_sub_type": -1,
            "agent_type": 0,
            "user_name": self.hub_user,
            "password": self.hub_password,
        }
        self.publish(req)

    def token(self, payload):
        self.sessiontoken = payload[HubFields.TOKEN]

    def announce(self):
        req = {"req_type": RequestType.ANNOUNCE, "req_sub_type": -1, "agent_type": 0}
        self.publish(req)

    def parse_parameters(self, payload):
        parameters = payload["params_data"]
        for parameter in parameters:
            name = parameter[HubFields.PARAMETER_NAME]
            value = parameter[HubFields.PARAMETER_VALUE]

            if name == "alarmDevicePass":
                self._vedo["password"] = value
            elif name == "alarmLocalAddress":
                self._vedo["host"] = value
            elif name == "alarmLocalPort":
                self._vedo["port"] = value
            elif name == "vipEnable":
                self._vip["enable"] = value == "1"
            elif name == "musicEnable":
                self._music["enable"] = value == "1"

        req = {"req_type": RequestType.ANNOUNCE, "req_sub_type": -1, "agent_type": 0}
        self.publish(req)

    def publish(self, data):
        if self._stopping.is_set():
            return
        publish(
            self.client,
            self.topic_rx,
            self.agent_id,
            self.sequence_id,
            self.sessiontoken,
            data,
        )
        self.sequence_id = self.sequence_id + 1

    def update_sensor(self, id, description, data):
        try:
            if HubClasses.POWER_CONSUMPTION in id or HubClasses.FTV in id:
                value = format(float(data[HubFields.INSTANT_POWER]), ".2f")
                prod = data[HubFields.PRODUCTION] == "1"
                sensor = PowerSensor(id, description, value, prod)
            else:
                value = format(float(data[HubFields.TEMPERATURE]), ".1f")
                value = float(value) / 10
                sensor = TemperatureSensor(id, description, value)

                if (
                    data["type"] == 9 and data["sub_type"] == 16
                ):  # Add the humidity sensor
                    humidity = data[HubFields.HUMIDITY]
                    humidity_sensor = HumiditySensor(id, description, humidity)
                    self.add_or_update_sensor(humidity_sensor, humidity)

            self.add_or_update_sensor(sensor, value)
        except Exception as e:
            _LOGGER.exception("Error updating sensor %s", e)

    def add_or_update_sensor(self, sensor, value):
        name = sensor.entity_name
        if sensor.name not in self.sensors:  # Add the new sensor
            if hasattr(self, "sensor_add_entities"):
                self.sensor_add_entities([sensor])
                self.sensors[name] = sensor
                _LOGGER.info("added the sensor %s", name)
        else:
            self.sensors[name].update_state(value)
            # _LOGGER.debug("updated the sensor %s", name)

    def update_climate_select(self, id, description, auto_man):
        """Create or update a thermostat selector on the HA event loop."""
        if self._stopping.is_set():
            return
        if id not in self.climate_selects:
            selector = ComelitClimateSelect(id, description, auto_man, CommandHub(self))
            self.climate_selects[id] = selector
            if self.select_add_entities is not None:
                self.select_add_entities([selector])
        else:
            self.climate_selects[id].update_auto_man(auto_man)

    def update_climate(self, id, description, data):
        try:
            if HubClasses.TEMPERATURE not in id:
                raise ValueError(f"{id} is not a climate entity")
            measured_temp = format(float(data[HubFields.TEMPERATURE]), ".1f")
            measured_temp = float(measured_temp) / 10

            target = format(float(data[HubFields.TARGET_TEMPERATURE]), ".1f")
            target = float(target) / 10

            auto_man = int(data["auto_man"])
            is_enabled = auto_man == 2
            is_winter_season = bool(int(data[HubFields.WINTER_SEASON]))
            status = bool(int(data[HubFields.STATUS]) & 1)
            state_dict = {
                "auto_man": auto_man,
                "is_enabled": is_enabled,
                "is_winter_season": is_winter_season,
                "status": status,
                "measured_temperature": measured_temp,
                "target_temperature": target,
            }

            # support sensors without humidity
            if HubFields.HUMIDITY in data:
                state_dict["measured_humidity"] = float(data[HubFields.HUMIDITY])

            if self.hass is not None:
                self.hass.loop.call_soon_threadsafe(
                    self.update_climate_select,
                    id,
                    description,
                    auto_man,
                )

            climate = ComelitClimate(id, description, state_dict, CommandHub(self))

            name = climate.entity_name
            if climate.name not in self.climates:  # Add the new sensor
                if hasattr(self, "climate_add_entities"):
                    self.climate_add_entities([climate])
                    self.climates[name] = climate
                    _LOGGER.info("added the climate %s", name)
            else:
                self.climates[name].update_state(state_dict)
                # _LOGGER.debug("updated the climate %s", name)
        except Exception as e:
            _LOGGER.exception("Error updating climate %s %s", e, data)

    def update_light(self, id, description, data):
        try:
            # _LOGGER.debug("update_light: %s has data %s", description, data)

            # Dimmable light (3=light, 4=dimmable)
            if data["type"] == 3 and data["sub_type"] == 4:
                brightness = int(data["bright"])
                rgb = None
            elif data["type"] == 3 and data["sub_type"] == 2:
                brightness = int(data["bright"])
                rgb = tuple(int(x) for x in data["rgb_value"])
            else:
                brightness = None
                rgb = None

            if data["status"] == "0":
                state = STATE_OFF
            else:
                state = STATE_ON

            light = ComelitLight(
                id, description, state, brightness, rgb, CommandHub(self)
            )
            if id not in self.lights:  # Add the new sensor
                if hasattr(self, "light_add_entities"):
                    self.light_add_entities([light])
                    self.lights[id] = light
                    _LOGGER.info(
                        "added the light %s %s", description, light.entity_name
                    )
            else:
                # _LOGGER.debug(f"updating the light {description} {light.entity_name} with state {state}")
                self.lights[id].sync_with_hub(state, brightness, rgb)
        except Exception as e:
            _LOGGER.exception("Error updating light %s", e)

    def update_cover(self, id, description, data, status_key):
        try:
            if "position" in data:
                if data["status"] == "0":
                    # Not moving
                    if data[status_key] == "1":
                        state = STATE_OPEN
                    else:
                        state = STATE_CLOSED
                elif data["status"] == "1":
                    state = STATE_OPENING
                elif data["status"] == "2":
                    state = STATE_CLOSING

                position = int(100 * float(data["position"]) / 255)
            else:  # unable to define the position. works for legacy cover
                state = STATE_UNKNOWN
                position = -1

            if id in self.covers:
                _LOGGER.debug(
                    "update_cover: updating the cover %s with state %s and position %f",
                    id,
                    state,
                    position,
                )
                self.covers[id].update_state(state, position)
            else:  # Add the new cover
                if hasattr(self, "cover_add_entities"):
                    cover = ComelitCover(
                        id, description, state, position, CommandHub(self)
                    )
                    self.cover_add_entities([cover])
                    self.covers[id] = cover
                    _LOGGER.info("update_cover: added the cover %s %s", description, id)

        except Exception as e:
            _LOGGER.exception("Error updating the cover %s", e)

    def update_scenario(self, id, description, _data=None):
        try:
            scene = ComelitScenario(id, description, SceneHub(self))
            if id not in self.scenes:  # Add the new cover
                if hasattr(self, "scene_add_entities"):
                    self.scene_add_entities([scene])
                    self.scenes[id] = scene
                    _LOGGER.info("added the scene %s %s", description, id)
        except Exception as e:
            _LOGGER.exception("Error updating the scene %s", e)

    def update_switch(self, id, description, data):
        try:
            switch = ComelitSwitch(id, description, None, CommandHub(self))
            if data[HubFields.STATUS] == "1":
                state = STATE_ON
            else:
                state = STATE_OFF

            if id not in self.switches:  # Add the new cover
                if hasattr(self, "switch_add_entities"):
                    self.switch_add_entities([switch])
                    self.switches[id] = switch
                    _LOGGER.info("added the switch %s %s", description, id)
            else:
                # _LOGGER.debug("updating the switch %s %s", description, id)
                self.switches[id].update_state(state)
        except Exception as e:
            _LOGGER.exception("Error updating the switch %s", e)

    def update_entities(self, elements):
        try:
            for item in elements:
                entity_id = item[HubFields.ID]
                _LOGGER.debug("processing item %s", entity_id)

                if HubClasses.LOGICAL in entity_id:
                    self.update_logical(item)

                self.update_entity(entity_id, item.get(HubFields.DATA, item))
        except Exception as e:
            _LOGGER.exception("Update entities error: %s", e)

    def update_logical(self, item):
        for logical_element in item[HubFields.DATA][HubFields.ELEMENTS]:
            logical_data = logical_element[HubFields.DATA]
            if HubClasses.LOGICAL in logical_data[HubFields.ID]:
                self.update_entities(logical_data[HubFields.ELEMENTS])
            else:
                self.update_entities([logical_data])

    def update_entity(self, entity_id, item):
        # The first matching class wins (FTV and POWER_CONSUMPTION share "DOM#CN")
        handlers = (
            (HubClasses.POWER_CONSUMPTION, self.update_sensor),
            (HubClasses.TEMPERATURE, self.update_temperature),
            (HubClasses.LIGHT, self.update_light),
            (HubClasses.COVER, self.update_blind),
            (HubClasses.AUTOMATION, self.update_automation),
            (HubClasses.SCENARIO, self.update_scenario),
            (HubClasses.OTHER, self.update_switch),
        )
        for hub_class, handler in handlers:
            if hub_class in entity_id:
                handler(entity_id, item[HubFields.DESCRIPTION], item)
                return

    def update_temperature(self, id, description, data):
        self.update_sensor(id, description, data)
        # skip creating the climate for the PT100 sensor and add compatibility for ONE
        if data.get(HubFields.SUB_TYPE) in (16, 12):
            self.update_climate(id, description, data)

    def update_blind(self, id, description, data):
        _LOGGER.debug("processing cover %s: %s", description, data)
        self.update_cover(id, description, data, HubFields.COVER_STATUS)

    def update_automation(self, id, description, data):
        self.update_cover(id, description, data, HubFields.STATUS)

    def status(self, payload):
        _LOGGER.debug("Dispatching status")
        try:
            elements = payload["out_data"][0][HubFields.ELEMENTS]
            self.update_entities(elements)
        except Exception as e:
            _LOGGER.exception("Status error: %s", e)


def update_status(hub):
    try:
        _LOGGER.debug("Publishing the status request")
        req = {
            "req_type": RequestType.STATUS,
            "req_sub_type": -1,
            "obj_id": "GEN#17#13#1",
            "detail_level": 1,
        }
        hub.publish(req)
    except Exception as e:
        _LOGGER.exception("Error updating status: %s", e)


# Make a request for status
class StatusUpdater(Thread):
    def __init__(self, name, scan_interval, hub):
        Thread.__init__(self)
        self.name = name
        self._scan_interval = scan_interval
        self.hub = hub
        # Do not call this _stop: Thread uses that name internally for join().
        self._stop_event = Event()

    def stop(self):
        """Wake the thread immediately, including during a long polling interval."""
        self._stop_event.set()

    def run(self):
        _LOGGER.debug("Comelit Hub status snapshot started")
        while not self._stop_event.is_set():
            if self.hub.sessiontoken != "":
                update_status(self.hub)
            # Also wait when authentication has not provided a session token.
            if self._stop_event.wait(self._scan_interval):
                break
