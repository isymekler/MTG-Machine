import json
import os
import secrets
import socket
import string
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


PORT = int(os.environ.get("PORT", os.environ.get("MTG_MACHINE_PORT", "8765")))
PUBLIC_URL = (
    os.environ.get("MTG_MACHINE_PUBLIC_URL")
    or os.environ.get("RENDER_EXTERNAL_URL", "")
).rstrip("/")
MAX_PLAYERS = 4
MAX_GAMES = 100
MAX_BODY = 2 * 1024 * 1024
MAX_ACTIVITY = 200
GAME_IDLE_TTL = 6 * 60 * 60
ENDED_GAME_TTL = 60 * 60
LOCK = threading.RLock()
GAMES = {}
PAGE = Path(__file__).resolve().with_name("mtg-receipt-machine.html")


class ApiError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


def new_token():
    return secrets.token_urlsafe(32)


def get_lan_ip():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def cleanup_games(now):
    expired = [
        code for code, game in GAMES.items()
        if (game["ended"] and now - game.get("ended_at", now) > ENDED_GAME_TTL)
        or now - game["host_seen"] > GAME_IDLE_TTL
    ]
    for code in expired:
        del GAMES[code]


def build_join_url(port, code):
    if PUBLIC_URL:
        parsed = urlsplit(PUBLIC_URL)
        if parsed.scheme != "https" or not parsed.netloc or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ApiError(500, "MTG_MACHINE_PUBLIC_URL must be an HTTPS origin, such as https://cards.example.com.")
        base_url = PUBLIC_URL
    else:
        base_url = "http://{}:{}".format(get_lan_ip(), port)
    return "{}/?role=player&game={}".format(base_url, code)


def add_activity(game, player_name, action):
    game["next_activity_id"] += 1
    game["activity"].append({
        "id": game["next_activity_id"],
        "player_name": player_name,
        "action": action,
        "created_at": time.time(),
    })
    if len(game["activity"]) > MAX_ACTIVITY:
        del game["activity"][:-MAX_ACTIVITY]


class Handler(BaseHTTPRequestHandler):
    server_version = "MTGMachine/1.0"

    def send_json(self, status, value):
        body = json.dumps(value, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(400, "Invalid request length.")
        if length < 1 or length > MAX_BODY:
            raise ApiError(413, "Request body is missing or too large.")
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "Invalid JSON request.")
        if not isinstance(value, dict):
            raise ApiError(400, "JSON request must be an object.")
        return value

    def query_value(self, key):
        values = parse_qs(urlsplit(self.path).query).get(key, [])
        return values[0] if values else ""

    def require_game(self, code):
        cleanup_games(time.time())
        game = GAMES.get(str(code).upper())
        if game is None:
            raise ApiError(404, "Game code is incorrect or the lobby has expired.")
        return game

    def require_host(self, token):
        cleanup_games(time.time())
        if token:
            for game in GAMES.values():
                if secrets.compare_digest(token, game["host_token"]):
                    return game
        raise ApiError(403, "Invalid host token.")

    def require_player(self, token):
        cleanup_games(time.time())
        if token:
            for game in GAMES.values():
                for player in game["players"]:
                    if secrets.compare_digest(token, player["token"]):
                        return game, player
        raise ApiError(403, "Invalid player token.")

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path in ("/", "/index.html", "/player"):
                page = PAGE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(page)
            elif path == "/api/health":
                self.send_json(200, {"ok": True})
            elif path == "/api/activity":
                with LOCK:
                    token = self.query_value("token")
                    try:
                        game = self.require_host(token)
                        game["host_seen"] = time.time()
                    except ApiError:
                        game, _ = self.require_player(token)
                    try:
                        after = int(self.query_value("after") or "0")
                    except ValueError:
                        raise ApiError(400, "Invalid activity cursor.")
                    if after < 0:
                        raise ApiError(400, "Invalid activity cursor.")
                    items = [
                        {
                            "id": item["id"],
                            "player_name": item["player_name"],
                            "action": item["action"],
                            "created_at": item["created_at"],
                        }
                        for item in game["activity"] if item["id"] > after
                    ]
                    self.send_json(200, {"items": items})
            elif path == "/api/host/state":
                with LOCK:
                    game = self.require_host(self.query_value("token"))
                    game["host_seen"] = time.time()
                    self.send_json(200, {
                        "game_code": game["code"],
                        "join_url": game["join_url"],
                        "started": game["started"],
                        "ended": game["ended"],
                        "round": game["round"],
                        "players": [
                            {
                                "id": p["id"],
                                "name": p["name"],
                                "deck_count": p["deck_count"],
                                "seat": p["seat"],
                                "ready": p["ready"],
                            }
                            for p in game["players"]
                        ],
                    })
            elif path == "/api/host/events":
                with LOCK:
                    game = self.require_host(self.query_value("token"))
                    game["host_seen"] = time.time()
                    events = game["events"]
                    game["events"] = []
                    self.send_json(200, {"events": events})
            elif path == "/api/player/state":
                with LOCK:
                    game, player = self.require_player(self.query_value("token"))
                    self.send_json(200, {
                        "started": game["started"],
                        "ended": game["ended"],
                        "round": game["round"],
                        "ready": player["ready"],
                        "host_online": time.time() - game["host_seen"] < 10,
                        "player": {"id": player["id"], "name": player["name"], "seat": player["seat"]},
                    })
            else:
                self.send_json(404, {"error": "Not found."})
        except ApiError as error:
            self.send_json(error.status, {"error": error.message})
        except OSError as error:
            self.send_json(500, {"error": "Server could not read the app: " + str(error)})

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            data = self.read_json()
            if path == "/api/create":
                with LOCK:
                    now = time.time()
                    cleanup_games(now)
                    if len(GAMES) >= MAX_GAMES:
                        raise ApiError(503, "The relay is at lobby capacity. Try again later.")
                    code = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
                    while code in GAMES:
                        code = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
                    join_url = build_join_url(self.server.server_port, code)
                    game = {
                        "code": code,
                        "join_url": join_url,
                        "host_token": new_token(),
                        "players": [],
                        "events": [],
                        "activity": [],
                        "next_activity_id": 0,
                        "started": False,
                        "ended": False,
                        "round": 1,
                        "host_seen": now,
                    }
                    GAMES[code] = game
                    self.send_json(200, {"game_code": code, "host_token": game["host_token"], "join_url": join_url})
            elif path == "/api/join":
                with LOCK:
                    game = self.require_game(data.get("game_code", ""))
                    if game["ended"] or game["started"]:
                        raise ApiError(409, "This game is no longer accepting players.")
                    client_id = str(data.get("client_id", ""))
                    name = str(data.get("name", "")).strip()
                    try:
                        deck_count = int(data.get("deck_count", 0))
                    except (TypeError, ValueError):
                        deck_count = 0
                    if not client_id or len(client_id) > 100:
                        raise ApiError(400, "Invalid player session.")
                    if not name or len(name) > 40:
                        raise ApiError(400, "Enter a player name up to 40 characters.")
                    if deck_count < 1 or deck_count > 1000:
                        raise ApiError(400, "The submitted deck is empty or too large.")
                    player = next((p for p in game["players"] if p["client_id"] == client_id), None)
                    if player is None:
                        if len(game["players"]) >= MAX_PLAYERS:
                            raise ApiError(409, "This game already has four players.")
                        player = {
                            "id": new_token(),
                            "token": new_token(),
                            "client_id": client_id,
                            "name": name,
                            "deck_count": deck_count,
                            "seat": len(game["players"]) + 1,
                            "ready": True,
                        }
                        game["players"].append(player)
                    else:
                        player["name"] = name
                        player["deck_count"] = deck_count
                        player["ready"] = True
                    self.send_json(200, {
                        "player_id": player["id"],
                        "player_token": player["token"],
                        "name": player["name"],
                        "seat": player["seat"],
                        "round": game["round"],
                    })
            elif path == "/api/start":
                with LOCK:
                    game = self.require_host(str(data.get("host_token", "")))
                    if not game["players"]:
                        raise ApiError(409, "At least one player must join before starting.")
                    if game["ended"]:
                        raise ApiError(409, "This lobby has ended.")
                    if any(not player["ready"] for player in game["players"]):
                        raise ApiError(409, "Every player must choose a deck before starting.")
                    game["started"] = True
                    game["host_seen"] = time.time()
                    self.send_json(200, {"started": True})
            elif path == "/api/new-game":
                with LOCK:
                    game = self.require_host(str(data.get("host_token", "")))
                    if not game["started"] or game["ended"]:
                        raise ApiError(409, "There is no active game to restart.")
                    game["started"] = False
                    game["round"] += 1
                    for player in game["players"]:
                        player["ready"] = False
                    game["host_seen"] = time.time()
                    add_activity(game, "Host", "new_game")
                    self.send_json(200, {"started": False, "round": game["round"]})
            elif path == "/api/ready":
                with LOCK:
                    game, player = self.require_player(str(data.get("player_token", "")))
                    if game["started"] or game["ended"]:
                        raise ApiError(409, "The lobby is not accepting deck changes.")
                    try:
                        round_number = int(data.get("round", 0))
                    except (TypeError, ValueError):
                        round_number = 0
                    if round_number != game["round"]:
                        raise ApiError(409, "The lobby has moved to a different game.")
                    mode = str(data.get("mode", ""))
                    if mode == "new":
                        name = str(data.get("name", "")).strip()
                        try:
                            deck_count = int(data.get("deck_count", 0))
                        except (TypeError, ValueError):
                            deck_count = 0
                        if not name or len(name) > 40:
                            raise ApiError(400, "Enter a player name up to 40 characters.")
                        if deck_count < 1 or deck_count > 1000:
                            raise ApiError(400, "The submitted deck is empty or too large.")
                        player["name"] = name
                        player["deck_count"] = deck_count
                    elif mode != "same":
                        raise ApiError(400, "Choose the current deck or submit a new deck.")
                    player["ready"] = True
                    self.send_json(200, {
                        "ready": True,
                        "round": game["round"],
                        "name": player["name"],
                        "deck_count": player["deck_count"],
                    })
            elif path == "/api/action":
                with LOCK:
                    game, player = self.require_player(str(data.get("player_token", "")))
                    if not game["started"] or game["ended"]:
                        raise ApiError(409, "The game is not active.")
                    if time.time() - game["host_seen"] >= 10:
                        raise ApiError(503, "The printer host is offline.")
                    action = str(data.get("action", ""))
                    if action not in ("draw", "tutor_print", "tutor_place", "shuffle", "reset"):
                        raise ApiError(400, "Unknown player action.")
                    event = {
                        "action": action,
                        "player_id": player["id"],
                        "player_name": player["name"],
                        "created_at": time.time(),
                    }
                    if action in ("draw", "tutor_print"):
                        card = data.get("card")
                        if not isinstance(card, dict) or not isinstance(card.get("faces"), list):
                            raise ApiError(400, "Print action is missing card data.")
                        event["card"] = card
                    elif action == "tutor_place":
                        try:
                            position = int(data.get("position", 0))
                        except (TypeError, ValueError):
                            position = 0
                        if position < 1:
                            raise ApiError(400, "Library position must be at least one.")
                        event["card_name"] = str(data.get("card_name", ""))[:200]
                        event["position"] = position
                    if len(game["events"]) >= 1000:
                        raise ApiError(503, "The host event queue is full.")
                    game["events"].append(event)
                    add_activity(game, player["name"], action)
                    self.send_json(202, {"accepted": True})
            elif path == "/api/end":
                with LOCK:
                    game = self.require_host(str(data.get("host_token", "")))
                    game["ended"] = True
                    game["started"] = False
                    game["ended_at"] = time.time()
                    self.send_json(200, {"ended": True})
            else:
                self.send_json(404, {"error": "Not found."})
        except ApiError as error:
            self.send_json(error.status, {"error": error.message})
        except (BrokenPipeError, ConnectionResetError):
            return

    def log_message(self, format_string, *args):
        print("{} - {}".format(self.address_string(), format_string % args))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    print("MTG Machine local relay")
    if PUBLIC_URL:
        print("Open {} on the printer-host phone.".format(PUBLIC_URL))
    else:
        print("Open http://localhost:{}/ on the printer computer.".format(PORT))
        print("On first run, allow Python through Windows Firewall on Private networks.")
    Server(("0.0.0.0", PORT), Handler).serve_forever()
