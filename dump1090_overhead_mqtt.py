import time
import requests
import json
import math
import paho.mqtt.client as mqtt
from datetime import datetime, timedelta, timezone

HOME_LAT = <00.0000000>
HOME_LON = <-00.0000000>
MAX_DISTANCE_MILES = 2

# dump1090-fa git repo that will work for this: https://github.com/flightaware/dump1090.git
DUMP1090_URL = "http://localhost/aircraft.json"
VR_URL = "http://localhost:8083/VirtualRadar/aircraftlist.json"
AEROAPI_URL = "https://aeroapi.flightaware.com/aeroapi"

MQTT_BROKER = "home assistant url goes here"
MQTT_PORT = 1883
MQTT_TOPIC = "aircraft/overhead"
MQTT_CLIENT_ID = "dump1090_overhead_notifier"
MQTT_USER = "user"
MQTT_PASSWORD = "password"

POLL_INTERVAL = 5

def check_enabled():
    headers = {
        "Authorization": f"Bearer <ha key goes here>",
        "Content-Type": "application/json",
    }
    response = requests.get(f"https://ha_server_goes_here/api/states/automation.speak_planes", headers=headers)
    response.raise_for_status()
    data = response.json()
    is_enabled = data.get("state") == "on"
    if is_enabled == True:
        return 1
    else:
        return 0


def fetch_op(dump_flight):
    response_vr = requests.get(VR_URL)
    if response_vr.status_code == 200:
        data_vr = response_vr.json()
        vr_list = data_vr.get("acList", [])
        for vr_flight in vr_list:
            if vr_flight.get("Call") == dump_flight:
                if vr_flight.get("Mil") == "true":
                    return "Military"
                if vr_flight.get("IsCharterFlight") == "true":
                    return "Charter"
                return vr_flight.get("Op", "Unknown").strip()
        return "Unfound"
    else:
        print(f"Failed to fetch VirtualRadar JSON.")
        return "Unknown"

def fetch_aeroapi(op_flight):
    print(f"Paid API call!")
    end_time = datetime.now(timezone.utc)
    start_time = end_time - timedelta(hours=6)
    start_str = start_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_str = end_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    full_url = f"{AEROAPI_URL}/flights/{op_flight}?start={start_str}&end={end_str}"
    aeroapi_headers = {"x-apikey": "aeroapi key goes here"}
    response_aeroapi = requests.get(full_url, headers=aeroapi_headers)
    if response_aeroapi.status_code == 200:
        data_aeroapi = response_aeroapi.json()
        flight = data_aeroapi.get("flights",[])
        if flight:
            dest = flight[0].get("destination").get("city")
            origin = flight[0].get("origin").get("city")
            return dest, origin
        else:
            return "Unknown", "Unknown"
    else:
        print(f"Failed to fetch from AeroAPI. URL: {full_url}")
        return "Unknown", "Unknown"

def haversine_distance(lat1, lon1, lat2, lon2):
    """Calculate the great-circle distance between two points in miles."""
    R = 3958.8  # Earth radius in miles
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (math.sin(delta_phi / 2) ** 2 +
         math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c

def on_connect(client, userdata, flags, rc):
    if rc == 0:
        print("Connected to MQTT Broker successfully.")
    else:
        print(f"Failed to connect, return code {rc}")

def main():
    # Setup MQTT Client
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, MQTT_CLIENT_ID)
    client.on_connect = on_connect
    client.username_pw_set(MQTT_USER, MQTT_PASSWORD)

    client.connect(MQTT_BROKER, MQTT_PORT, 60)
    client.loop_start()

    # Track already alerted planes to prevent spamming while they are in the zone
    active_alerts = {}

    print(f"Starting dump1090 overhead tracking...")
    print(f"Target: Lat {HOME_LAT}, Lon {HOME_LON} | Radius: {MAX_DISTANCE_MILES} miles")

    try:
        while True:
            try:
                response = requests.get(DUMP1090_URL, timeout=3)
                if response.status_code == 200:
                    data = response.json()
                    aircraft_list = data.get("aircraft", [])
                    
                    current_seen_hexes = set()

                    for ac in aircraft_list:
                        ac_lat = ac.get("lat")
                        ac_lon = ac.get("lon")
                        ac_head = ac.get("nav_heading", "Unknown")
                        hex_id = ac.get("hex")
                        flight = ac.get("flight", "Unknown").strip()
                        altitude = ac.get("alt_baro", ac.get("altitude", "unknown"))

                        # We need both lat and lon coordinates to check distance
                        if ac_lat is not None and ac_lon is not None and altitude <= 10000 and hex_id:
                            distance = haversine_distance(HOME_LAT, HOME_LON, ac_lat, ac_lon)

                            if distance <= MAX_DISTANCE_MILES:
                                current_seen_hexes.add(hex_id)
                                
                                # Send payload if it's a newly entered aircraft
                                if hex_id not in active_alerts:
                                    op = fetch_op(flight).strip()
                                    enabled = check_enabled()
                                    if op not in ("Private", "Unknown", "Military", "Charter") and enabled == 1:
                                        aeroapi_dest, aeroapi_origin = fetch_aeroapi(flight)
                                    else:
                                        aeroapi_dest = "Unknown"
                                        aeroapi_origin = "Unknown"

                                    payload = {
                                        "hex": hex_id,
                                        "flight": flight,
                                        "distance_miles": round(distance, 2),
                                        "altitude_feet": altitude,
                                        "lat": ac_lat,
                                        "lon": ac_lon,
                                        "from": aeroapi_origin,
                                        "to": aeroapi_dest,
                                        "op": op,
                                        "ac_head": ac_head,
                                        "timestamp": time.time()
                                    }
                                    
                                    # Publish to MQTT
                                    json_payload = json.dumps(payload)
                                    print(json_payload)
                                    client.publish(MQTT_TOPIC, json_payload, qos=1)
                                    print(f"ALERT: Flight {flight} ({hex_id}) is overhead! Dist: {round(distance, 2)} mi, Alt: {altitude}")
                                    
                                    active_alerts[hex_id] = time.time()

                    # Clean up tracked hex IDs that left the radius
                    for cached_hex in list(active_alerts.keys()):
                        if cached_hex not in current_seen_hexes:
                            print(f"Flight left overhead zone: {cached_hex}")
                            del active_alerts[cached_hex]

            except requests.exceptions.RequestException as e:
                print(f"Error reading dump1090 feed: {e}")

            time.sleep(POLL_INTERVAL)

    except KeyboardInterrupt:
        print("Stopping tracker...")
    finally:
        client.loop_stop()
        client.disconnect()

if __name__ == "__main__":
    main()
