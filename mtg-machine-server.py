import html
import json
import os
import re
import secrets
import socket
import string
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


PORT = int(os.environ.get("PORT", os.environ.get("MTG_MACHINE_PORT", "8765")))
PUBLIC_URL = (
    os.environ.get("MTG_MACHINE_PUBLIC_URL")
    or os.environ.get("RENDER_EXTERNAL_URL", "")
).rstrip("/")
MAX_PLAYERS = 8
MAX_STANDARD_PLAYERS = 4
DRAFT_PLAYER_COUNTS = {"booster": MAX_PLAYERS, "winston": 2, "pick_two": 4}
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


def draft_player_count(game):
    return DRAFT_PLAYER_COUNTS[game["draft_format"]]


def valid_draft_card(card):
    return (
        isinstance(card, dict)
        and isinstance(card.get("name"), str)
        and isinstance(card.get("faces"), list)
        and bool(card["faces"])
    )


def draft_player_state(game, player):
    draft = game.get("draft")
    if not draft:
        raise ApiError(409, "The draft has not started.")
    seat_index = player["seat"] - 1
    phase = game["phase"]
    draft_format = game["draft_format"]
    if draft_format == "winston":
        can_pick = phase == "draft" and seat_index == draft["turn"]
        pile_index = draft["pile_index"] if can_pick else None
        pile = draft["piles"][pile_index] if can_pick else []
        return {
            "phase": phase,
            "draft_format": draft_format,
            "draft_set": game["draft_set"],
            "pack_number": 1,
            "pick_number": draft["pick_number"],
            "can_pick": can_pick,
            "picked": not can_pick,
            "pack": [],
            "winston_pile_index": pile_index,
            "winston_pile": pile,
            "winston_stack_count": len(draft["stack"]),
            "pool": draft["pools"][seat_index],
            "built_deck": player.get("draft_build"),
        }
    can_pick = phase == "draft" and seat_index not in draft["picked"]
    pack = draft["current_packs"][seat_index] if can_pick else []
    return {
        "phase": phase,
        "draft_format": draft_format,
        "draft_set": game["draft_set"],
        "pack_number": draft["round_index"] + 1,
        "pick_number": draft["pick_number"],
        "can_pick": can_pick,
        "picked": seat_index in draft["picked"],
        "pack": pack,
        "pick_count": min(2, len(pack)) if draft_format == "pick_two" else 1,
        "pool": draft["pools"][seat_index],
        "built_deck": player.get("draft_build"),
    }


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
            elif path == "/api/news":
                request = urllib.request.Request(
                    "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml",
                    headers={"User-Agent": "MTG-Machine/1.0", "Accept": "application/rss+xml, application/xml"},
                )
                try:
                    with urllib.request.urlopen(request, timeout=8) as response:
                        feed = ET.fromstring(response.read(2 * 1024 * 1024))
                except (OSError, ET.ParseError) as error:
                    raise ApiError(502, "Could not fetch the New York Times RSS feed: " + str(error))
                channel = feed.find("channel")
                if channel is None:
                    raise ApiError(502, "The New York Times RSS feed has an unexpected format.")
                items = []
                for item in channel.findall("item")[:10]:
                    title = " ".join((item.findtext("title") or "").split())
                    summary = item.findtext("description") or ""
                    summary = html.unescape(re.sub(r"<[^>]*>", " ", summary))
                    summary = " ".join(summary.split())
                    if title:
                        items.append({"title": title[:180], "summary": summary[:500]})
                if not items:
                    raise ApiError(502, "The New York Times RSS feed did not contain any headlines.")
                self.send_json(200, {
                    "title": channel.findtext("title") or "New York Times",
                    "date": time.strftime("%B %d, %Y"),
                    "items": items,
                })
            elif path == "/api/info":
                with LOCK:
                    game = self.require_game(self.query_value("game_code"))
                    self.send_json(200, {
                        "game_code": game["code"],
                        "game_mode": game["game_mode"],
                        "draft_format": game["draft_format"],
                        "draft_set": game["draft_set"],
                    })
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
                        "game_mode": game["game_mode"],
                        "draft_format": game["draft_format"],
                        "draft_set": game["draft_set"],
                        "phase": game["phase"],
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
                        "game_mode": game["game_mode"],
                        "draft_format": game["draft_format"],
                        "draft_set": game["draft_set"],
                        "phase": game["phase"],
                        "ready": player["ready"],
                        "host_online": time.time() - game["host_seen"] < 10,
                        "player": {"id": player["id"], "name": player["name"], "seat": player["seat"]},
                    })
            elif path == "/api/draft/state":
                with LOCK:
                    game, player = self.require_player(self.query_value("token"))
                    self.send_json(200, draft_player_state(game, player))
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
                    game_mode = str(data.get("game_mode", "regular")).lower()
                    if game_mode not in ("regular", "commander", "draft"):
                        raise ApiError(400, "Choose Regular, Commander, or Draft as the game mode.")
                    draft_format = str(data.get("draft_format", "booster")).lower()
                    if game_mode == "draft" and draft_format not in DRAFT_PLAYER_COUNTS:
                        raise ApiError(400, "Choose Booster Draft, Winston Draft, or Pick-Two Draft.")
                    draft_set = str(data.get("draft_set", "")).strip().lower()
                    if game_mode == "draft" and not (2 <= len(draft_set) <= 8 and draft_set.isalnum()):
                        raise ApiError(400, "Enter a valid Scryfall set code for Draft.")
                    if game_mode != "draft":
                        draft_set = ""
                        draft_format = "booster"
                    code = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
                    while code in GAMES:
                        code = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
                    join_url = build_join_url(self.server.server_port, code)
                    game = {
                        "code": code,
                        "join_url": join_url,
                        "host_token": new_token(),
                        "game_mode": game_mode,
                        "draft_format": draft_format,
                        "draft_set": draft_set,
                        "players": [],
                        "events": [],
                        "activity": [],
                        "next_activity_id": 0,
                        "started": False,
                        "phase": "lobby",
                        "draft": None,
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
                    if game["game_mode"] != "draft" and (deck_count < 1 or deck_count > 1000):
                        raise ApiError(400, "The submitted deck is empty or too large.")
                    player = next((p for p in game["players"] if p["client_id"] == client_id), None)
                    if player is None:
                        capacity = draft_player_count(game) if game["game_mode"] == "draft" else MAX_STANDARD_PLAYERS
                        if len(game["players"]) >= capacity:
                            raise ApiError(409, "This game is at its player capacity.")
                        player = {
                            "id": new_token(),
                            "token": new_token(),
                            "client_id": client_id,
                            "name": name,
                            "deck_count": deck_count if game["game_mode"] != "draft" else 0,
                            "seat": len(game["players"]) + 1,
                            "ready": True,
                        }
                        game["players"].append(player)
                    else:
                        player["name"] = name
                        player["deck_count"] = deck_count if game["game_mode"] != "draft" else 0
                        player["ready"] = True
                    self.send_json(200, {
                        "player_id": player["id"],
                        "player_token": player["token"],
                        "name": player["name"],
                        "seat": player["seat"],
                        "round": game["round"],
                        "game_mode": game["game_mode"],
                    })
            elif path == "/api/draft/start":
                with LOCK:
                    game = self.require_host(str(data.get("host_token", "")))
                    if game["game_mode"] != "draft":
                        raise ApiError(409, "This lobby is not a Draft game.")
                    if game["ended"] or game["started"] or game["phase"] != "lobby":
                        raise ApiError(409, "This Draft lobby is not ready to start.")
                    player_count = draft_player_count(game)
                    if len(game["players"]) != player_count:
                        raise ApiError(409, "This Draft format requires exactly {} players.".format(player_count))
                    if any(not player["ready"] for player in game["players"]):
                        raise ApiError(409, "Every player must join before Draft starts.")
                    if game["draft_format"] == "winston":
                        cards = data.get("winston_cards")
                        if not isinstance(cards, list) or len(cards) != 90 or any(not valid_draft_card(card) for card in cards):
                            raise ApiError(400, "Winston Draft requires 90 valid cards from six booster packs.")
                        stack = list(cards)
                        game["draft"] = {
                            "stack": stack,
                            "piles": [[stack.pop()] for _ in range(3)],
                            "turn": 0,
                            "pile_index": 0,
                            "pick_number": 1,
                            "pools": [[] for _ in range(player_count)],
                        }
                    else:
                        rounds = data.get("packs")
                        if not isinstance(rounds, list) or len(rounds) != 3:
                            raise ApiError(400, "Draft requires three rounds of booster packs.")
                        validated_rounds = []
                        for pack_round in rounds:
                            if not isinstance(pack_round, list) or len(pack_round) != player_count:
                                raise ApiError(400, "Each Draft round must contain {} packs.".format(player_count))
                            validated_packs = []
                            for pack in pack_round:
                                if not isinstance(pack, list) or len(pack) != 15:
                                    raise ApiError(400, "Each generated Draft pack must contain 15 cards.")
                                if any(not valid_draft_card(card) for card in pack):
                                    raise ApiError(400, "A Draft pack contains invalid card data.")
                                validated_packs.append(list(pack))
                            validated_rounds.append(validated_packs)
                        game["draft"] = {
                            "round_packs": validated_rounds,
                            "current_packs": [list(pack) for pack in validated_rounds[0]],
                            "round_index": 0,
                            "pick_number": 1,
                            "picked": set(),
                            "pools": [[] for _ in range(player_count)],
                        }
                    game["started"] = True
                    game["phase"] = "draft"
                    game["host_seen"] = time.time()
                    add_activity(game, "Host", "draft_started")
                    self.send_json(200, {"started": True, "phase": game["phase"]})
            elif path == "/api/draft/pick":
                with LOCK:
                    game, player = self.require_player(str(data.get("player_token", "")))
                    if game["game_mode"] != "draft" or game["phase"] != "draft" or not game.get("draft"):
                        raise ApiError(409, "There is no active Draft pick.")
                    draft = game["draft"]
                    seat_index = player["seat"] - 1
                    if game["draft_format"] == "winston":
                        if seat_index != draft["turn"]:
                            raise ApiError(409, "It is not your Winston Draft turn.")
                        try:
                            pile_index = int(data.get("pile_index", -1))
                        except (TypeError, ValueError):
                            pile_index = -1
                        if pile_index != draft["pile_index"] or pile_index not in range(3):
                            raise ApiError(409, "The Winston Draft pile has changed.")
                        pile = draft["piles"][pile_index]
                        action = str(data.get("action", ""))
                        turn_complete = False
                        if action == "take":
                            if not pile:
                                raise ApiError(400, "That Winston Draft pile is empty.")
                            draft["pools"][seat_index].extend(pile)
                            pile.clear()
                            if draft["stack"]:
                                pile.append(draft["stack"].pop())
                            draft["turn"] = 1 - draft["turn"]
                            draft["pile_index"] = 0
                            turn_complete = True
                        elif action == "pass":
                            if not draft["stack"] and pile:
                                raise ApiError(400, "The stack is empty; take this pile to continue.")
                            if draft["stack"]:
                                pile.append(draft["stack"].pop())
                            draft["pile_index"] += 1
                            if draft["pile_index"] == 3:
                                if draft["stack"]:
                                    draft["pools"][seat_index].append(draft["stack"].pop())
                                draft["turn"] = 1 - draft["turn"]
                                draft["pile_index"] = 0
                                turn_complete = True
                        else:
                            raise ApiError(400, "Choose whether to take or pass the current Winston Draft pile.")
                        if not draft["stack"] and all(not pile_cards for pile_cards in draft["piles"]):
                            game["phase"] = "deck_build"
                            for draft_player in game["players"]:
                                draft_player["ready"] = False
                        if turn_complete:
                            draft["pick_number"] += 1
                        add_activity(game, player["name"], "draft_pick")
                        self.send_json(200, {
                            "accepted": True,
                            "phase": game["phase"],
                            "pick_number": draft["pick_number"],
                        })
                        return
                    if seat_index in draft["picked"]:
                        raise ApiError(409, "Your pick was submitted; wait for the other players.")
                    pack = draft["current_packs"][seat_index]
                    if game["draft_format"] == "pick_two":
                        indices = data.get("card_indices")
                        expected = min(2, len(pack))
                        if not isinstance(indices, list) or len(indices) != expected:
                            raise ApiError(400, "Choose two cards, or all remaining cards if fewer than two.")
                        if any(isinstance(index, bool) or not isinstance(index, int) for index in indices):
                            raise ApiError(400, "Pick-Two selections must be valid pack positions.")
                        if len(set(indices)) != len(indices) or any(index < 0 or index >= len(pack) for index in indices):
                            raise ApiError(400, "A selected card is not in your current pack.")
                    else:
                        try:
                            card_index = int(data.get("card_index", -1))
                        except (TypeError, ValueError):
                            card_index = -1
                        indices = [card_index]
                        if card_index < 0 or card_index >= len(pack):
                            raise ApiError(400, "Choose a card from your current pack.")
                    selected_cards = [pack[index] for index in sorted(indices)]
                    for index in sorted(indices, reverse=True):
                        del pack[index]
                    draft["pools"][seat_index].extend(selected_cards)
                    draft["picked"].add(seat_index)
                    if selected_cards:
                        add_activity(
                            game,
                            player["name"],
                            "draft_pick_two" if game["draft_format"] == "pick_two" and len(selected_cards) == 2 else "draft_pick",
                        )
                    player_count = draft_player_count(game)
                    if len(draft["picked"]) == player_count:
                        draft["picked"].clear()
                        if all(not current_pack for current_pack in draft["current_packs"]):
                            next_round = draft["round_index"] + 1
                            if next_round == 3:
                                game["phase"] = "deck_build"
                                for draft_player in game["players"]:
                                    draft_player["ready"] = False
                            else:
                                draft["round_index"] = next_round
                                draft["pick_number"] = 1
                                draft["current_packs"] = [
                                    list(pack) for pack in draft["round_packs"][next_round]
                                ]
                        else:
                            direction = 1 if draft["round_index"] in (0, 2) else -1
                            packs = draft["current_packs"]
                            draft["current_packs"] = [
                                packs[(seat_index - direction) % player_count]
                                for seat_index in range(player_count)
                            ]
                            draft["pick_number"] += 1
                    self.send_json(200, {
                        "accepted": True,
                        "phase": game["phase"],
                        "pick_number": draft["pick_number"],
                    })
            elif path == "/api/draft/build":
                with LOCK:
                    game, player = self.require_player(str(data.get("player_token", "")))
                    if game["game_mode"] != "draft" or game["phase"] != "deck_build" or not game.get("draft"):
                        raise ApiError(409, "Draft deck building is not open.")
                    selected = data.get("selected")
                    basics = data.get("basics")
                    if not isinstance(selected, list) or not isinstance(basics, dict):
                        raise ApiError(400, "Submit selected draft cards and basic land counts.")
                    pool = game["draft"]["pools"][player["seat"] - 1]
                    if any(isinstance(index, bool) or not isinstance(index, int) for index in selected):
                        raise ApiError(400, "Draft card selections must be valid pool positions.")
                    if len(set(selected)) != len(selected) or any(index < 0 or index >= len(pool) for index in selected):
                        raise ApiError(400, "A selected card is not in your draft pool.")
                    allowed_basics = ("Plains", "Island", "Swamp", "Mountain", "Forest")
                    land_counts = {}
                    for land in allowed_basics:
                        count = basics.get(land, 0)
                        if isinstance(count, bool) or not isinstance(count, int) or count < 0 or count > 1000:
                            raise ApiError(400, "Basic land counts must be non-negative whole numbers.")
                        land_counts[land] = count
                    deck_count = len(selected) + sum(land_counts.values())
                    if deck_count < 40 or deck_count > 1000:
                        raise ApiError(400, "A Draft deck must contain at least 40 cards.")
                    player["draft_build"] = {"selected": selected, "basics": land_counts}
                    player["deck_count"] = deck_count
                    player["ready"] = True
                    self.send_json(200, {"ready": True, "deck_count": deck_count})
            elif path == "/api/start":
                with LOCK:
                    game = self.require_host(str(data.get("host_token", "")))
                    if game["game_mode"] == "draft":
                        if game["phase"] != "deck_build" or not game.get("draft"):
                            raise ApiError(409, "Start the Draft and finish deck building first.")
                        if any(not player["ready"] or player["deck_count"] < 40 for player in game["players"]):
                            raise ApiError(409, "Every player must submit a Draft deck of at least 40 cards.")
                        game["started"] = True
                        game["phase"] = "playing"
                        game["host_seen"] = time.time()
                        self.send_json(200, {"started": True, "phase": game["phase"]})
                        return
                    if game["phase"] != "lobby" or not game["players"]:
                        raise ApiError(409, "At least one player must join before starting.")
                    if game["ended"]:
                        raise ApiError(409, "This lobby has ended.")
                    if any(not player["ready"] for player in game["players"]):
                        raise ApiError(409, "Every player must choose a deck before starting.")
                    game["started"] = True
                    game["phase"] = "playing"
                    game["host_seen"] = time.time()
                    self.send_json(200, {"started": True, "phase": game["phase"]})
            elif path == "/api/new-game":
                with LOCK:
                    game = self.require_host(str(data.get("host_token", "")))
                    if not game["started"] or game["ended"]:
                        raise ApiError(409, "There is no active game to restart.")
                    if game["game_mode"] == "draft" and not game.get("draft"):
                        raise ApiError(409, "The completed Draft pool is unavailable for deck rebuilding.")
                    game["started"] = False
                    game["round"] += 1
                    game["phase"] = "deck_build" if game["game_mode"] == "draft" else "lobby"
                    if game["game_mode"] != "draft":
                        game["draft"] = None
                    for player in game["players"]:
                        if game["game_mode"] == "draft":
                            player["ready"] = False
                            player["deck_count"] = 0
                        else:
                            player["ready"] = False
                            player["draft_build"] = None
                    game["host_seen"] = time.time()
                    add_activity(game, "Host", "new_game")
                    self.send_json(200, {"started": False, "round": game["round"]})
            elif path == "/api/ready":
                with LOCK:
                    game, player = self.require_player(str(data.get("player_token", "")))
                    if game["started"] or game["ended"] or game["game_mode"] == "draft":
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
                    if game["phase"] != "playing" or game["ended"]:
                        raise ApiError(409, "The game is not active.")
                    if time.time() - game["host_seen"] >= 10:
                        raise ApiError(503, "The printer host is offline.")
                    action = str(data.get("action", ""))
                    if action not in ("draw", "tutor_print", "token_print", "cascade", "add_to_library", "tutor_place", "return", "undo", "shuffle", "reset"):
                        raise ApiError(400, "Unknown player action.")
                    event = {
                        "action": action,
                        "player_id": player["id"],
                        "player_name": player["name"],
                        "created_at": time.time(),
                    }
                    if action in ("draw", "tutor_print", "token_print") or action == "cascade" and "card" in data:
                        card = data.get("card")
                        if not isinstance(card, dict) or not isinstance(card.get("faces"), list):
                            raise ApiError(400, "Print action is missing card data.")
                        event["card"] = card
                    elif action in ("tutor_place", "return", "add_to_library"):
                        try:
                            position = int(data.get("position", 0))
                        except (TypeError, ValueError):
                            position = 0
                        if position < 1:
                            raise ApiError(400, "Library position must be at least one.")
                        event["position"] = position
                        if action == "tutor_place":
                            event["card_name"] = str(data.get("card_name", ""))[:200]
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
                    game["phase"] = "ended"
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
