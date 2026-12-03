#!/usr/bin/env python3
"""
Zero-Dependency Asyncio HTTP + RFC 6455 WebSocket Multiplayer Server
for Classic 60-Card Pokémon TCG Online.
"""

import argparse
import asyncio
import base64
import gzip
import hashlib
import importlib
import json
import mimetypes
import os
import random
import string
import struct
import subprocess
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Set
from urllib.parse import parse_qs, unquote, urlparse

import engine.ai_player as _ai_player_mod
import engine.cards as _cards_mod
import engine.effect_interpreter as _effect_mod
import engine.tcg_engine as _tcg_engine_mod
from engine.ai_player import choose_ai_action
from engine.cards import CARDS, PRESET_DECKS, validate_deck
from engine.tcg_engine import TCGGame

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

_RELOAD_SEQ = 0


def _compute_app_version() -> str:
    try:
        rev = subprocess.check_output(
            ["git", "-C", str(BASE_DIR), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).decode("utf-8").strip()
    except Exception:
        rev = str(int(time.time()))
    return f"{rev}-r{_RELOAD_SEQ}"


APP_VERSION = _compute_app_version()


class WSConnection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self.id = str(uuid.uuid4())
        self.token: str = str(uuid.uuid4())
        self.name: str = "트레이너"
        self.room_id: Optional[str] = None
        self.closed: bool = False
        self._write_lock = asyncio.Lock()

    async def send_json(self, payload: dict) -> None:
        if self.closed:
            return
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        await self._send_frame(0x1, raw)

    async def _send_frame(self, opcode: int, data: bytes) -> None:
        if self.closed:
            return
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        length = len(data)
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", length))

        try:
            async with self._write_lock:
                self.writer.write(bytes(header) + data)
                await self.writer.drain()
        except Exception:
            self.closed = True

    async def recv_message(self) -> Optional[str]:
        fragments: List[bytes] = []
        msg_opcode: Optional[int] = None

        while not self.closed:
            try:
                head = await self.reader.readexactly(2)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                return None

            b1, b2 = head[0], head[1]
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F

            try:
                if length == 126:
                    ext = await self.reader.readexactly(2)
                    length = struct.unpack("!H", ext)[0]
                elif length == 127:
                    ext = await self.reader.readexactly(8)
                    length = struct.unpack("!Q", ext)[0]
                if length > 2 * 1024 * 1024:
                    self.closed = True
                    return None

                mask_key = await self.reader.readexactly(4) if masked else b""
                payload = await self.reader.readexactly(length) if length > 0 else b""
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                return None

            if masked and payload:
                unmasked = bytearray(length)
                for i in range(length):
                    unmasked[i] = payload[i] ^ mask_key[i & 3]
                payload = bytes(unmasked)

            if opcode == 0x8:  # Close
                await self._send_frame(0x8, b"")
                self.closed = True
                return None
            elif opcode == 0x9:  # Ping
                await self._send_frame(0xA, payload)
                continue
            elif opcode == 0xA:  # Pong
                continue
            elif opcode in (0x1, 0x2):
                msg_opcode = opcode
                fragments = [payload]
                if fin:
                    full = b"".join(fragments)
                    return full.decode("utf-8", errors="replace")
            elif opcode == 0x0 and msg_opcode is not None:
                fragments.append(payload)
                if fin:
                    full = b"".join(fragments)
                    return full.decode("utf-8", errors="replace")

        return None

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            try:
                self.writer.close()
                await self.writer.wait_closed()
            except Exception:
                pass


class GameRoom:
    def __init__(self, room_id: str, mode: str):
        self.room_id = room_id
        self.mode = mode  # "private", "quick", "ai"
        self.created_at = time.time()
        self.tokens: List[Optional[str]] = [None, None]
        self.conns: List[Optional[WSConnection]] = [None, None]
        self.names: List[str] = ["트레이너 1", "트레이너 2"]
        self.decks: List[List[str]] = [[], []]
        self.game: Optional[TCGGame] = None
        self.ai_task: Optional[asyncio.Task] = None
        self.action_trace: List[dict] = []


BATTLE_LOG_ARCHIVE: List[dict] = []
MAX_ARCHIVED_BATTLES = 30


def _record_room_action(room: GameRoom, pid: int, action: dict, ok: bool, msg: str) -> None:
    turn = room.game.turn_number if room.game else 0
    phase = room.game.phase if room.game else ""
    st = room.game.active_stadium_en_name() if room.game else None
    entry = {
        "ts": round(time.time(), 2),
        "turn": turn,
        "phase": phase,
        "pid": pid,
        "player": room.names[pid] if 0 <= pid < 2 else str(pid),
        "stadium": st,
        "action": action,
        "ok": ok,
        "msg": msg,
    }
    room.action_trace.append(entry)
    if len(room.action_trace) > 300:
        room.action_trace = room.action_trace[-300:]


def _archive_room_snapshot(room: GameRoom) -> dict:
    errors = [e for e in room.action_trace if not e["ok"]]
    return {
        "room_id": room.room_id,
        "mode": room.mode,
        "created_at": room.created_at,
        "players": list(room.names),
        "phase": room.game.phase if room.game else "none",
        "turn_number": room.game.turn_number if room.game else 0,
        "winner": room.game.winner if room.game else None,
        "win_reason": room.game.win_reason if room.game else "",
        "total_actions": len(room.action_trace),
        "error_count": len(errors),
        "errors": errors[-25:],
        "recent_actions": room.action_trace[-60:],
        "logs": (room.game.logs[-45:] if room.game else []),
    }


def _save_to_archive(room: GameRoom) -> None:
    snap = _archive_room_snapshot(room)
    for i, old in enumerate(BATTLE_LOG_ARCHIVE):
        if old["room_id"] == room.room_id:
            BATTLE_LOG_ARCHIVE[i] = snap
            return
    BATTLE_LOG_ARCHIVE.append(snap)
    if len(BATTLE_LOG_ARCHIVE) > MAX_ARCHIVED_BATTLES:
        del BATTLE_LOG_ARCHIVE[:-MAX_ARCHIVED_BATTLES]


class GameHub:
    def __init__(self):
        self.clients: Set[WSConnection] = set()
        self.rooms: Dict[str, GameRoom] = {}
        self.waiting_private_rooms: Dict[str, GameRoom] = {}
        self.queue: List[dict] = []  # [{"conn": WSConnection, "name": str, "deck": List[str]}]

    def _gen_room_code(self) -> str:
        chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        while True:
            code = "".join(random.choice(chars) for _ in range(6))
            if code not in self.rooms and code not in self.waiting_private_rooms:
                return code

    def lobby_stats(self) -> dict:
        active_games = sum(1 for r in self.rooms.values() if r.game and r.game.phase != "game_over")
        return {
            "online_count": len(self.clients),
            "queue_count": len(self.queue),
            "active_games": active_games,
            "version": APP_VERSION,
        }

    async def broadcast_version_update(self, version: str) -> None:
        msg = {"type": "version_update", "version": version}
        for c in list(self.clients):
            if not c.closed:
                await c.send_json(msg)

    async def broadcast_lobby_stats(self) -> None:
        msg = {"type": "lobby_stats", **self.lobby_stats()}
        for c in list(self.clients):
            if c.room_id is None and not c.closed:
                await c.send_json(msg)

    def remove_from_queue(self, conn: WSConnection) -> bool:
        before = len(self.queue)
        self.queue = [q for q in self.queue if q["conn"] is not conn and not q["conn"].closed]
        return len(self.queue) != before

    async def cancel_waiting_room_for(self, conn: WSConnection) -> None:
        to_del = []
        for code, room in self.waiting_private_rooms.items():
            if room.conns[0] is conn:
                to_del.append(code)
        for code in to_del:
            self.waiting_private_rooms.pop(code, None)
        if conn.room_id in to_del:
            conn.room_id = None

    async def broadcast_room_state(self, room: GameRoom) -> None:
        if not room.game:
            return
        for pid in (0, 1):
            c = room.conns[pid]
            if c and not c.closed:
                state = room.game.get_state_for_player(pid)
                state["mode"] = room.mode
                state["opponent_connected"] = True if room.game.players[1 - pid].is_ai else (
                    room.conns[1 - pid] is not None and not room.conns[1 - pid].closed
                )
                await c.send_json({"type": "game_state", "state": state})

    async def trigger_ai_if_needed(self, room: GameRoom) -> None:
        if not room.game or not room.game.players[1].is_ai:
            return
        if room.ai_task and not room.ai_task.done():
            return
        room.ai_task = asyncio.create_task(self._run_ai_loop(room))

    async def _run_ai_loop(self, room: GameRoom) -> None:
        try:
            safety = 0
            while room.game and room.game.phase != "game_over" and safety < 35:
                safety += 1
                act = choose_ai_action(room.game, pid=1)
                if act is None:
                    break
                delay = 0.35 if room.game.phase in ("choose_order", "setup") else 0.65
                await asyncio.sleep(delay)
                if not room.game or room.game.phase == "game_over":
                    break
                ok, _ = room.game.handle_action(1, act)
                if not ok:
                    # Fallback safety: end turn if stuck in main
                    if room.game.phase == "main" and room.game.active_player == 1 and not room.game.pending_prompts:
                        room.game.handle_action(1, {"type": "end_turn"})
                    else:
                        break
                await self.broadcast_room_state(room)
        except Exception as exc:
            print(f"[AI Loop Error] {exc}")

    async def handle_ws_message(self, conn: WSConnection, data: dict) -> None:
        mtype = data.get("type")

        if mtype == "hello":
            name = str(data.get("name") or "트레이너").strip()[:18] or "트레이너"
            token = str(data.get("token") or "").strip()
            conn.name = name
            if token:
                conn.token = token

            # Check if token belongs to an ongoing game room
            rejoined_room: Optional[GameRoom] = None
            rejoined_pid: int = -1
            for room in self.rooms.values():
                if room.game and room.game.phase != "game_over":
                    for pid in (0, 1):
                        if room.tokens[pid] == conn.token:
                            room.conns[pid] = conn
                            conn.room_id = room.room_id
                            rejoined_room = room
                            rejoined_pid = pid
                            break

            await conn.send_json({
                "type": "welcome",
                "token": conn.token,
                "name": conn.name,
                **self.lobby_stats(),
            })

            if rejoined_room:
                await self.broadcast_room_state(rejoined_room)
                other_c = rejoined_room.conns[1 - rejoined_pid]
                if other_c and not other_c.closed:
                    await other_c.send_json({"type": "toast", "kind": "info", "message": f"{conn.name} 님이 재접속했습니다."})
            else:
                await self.broadcast_lobby_stats()

        elif mtype == "join_queue":
            deck = data.get("deck", [])
            name = str(data.get("name") or conn.name).strip()[:18] or "트레이너"
            conn.name = name
            ok, err = validate_deck(deck)
            if not ok:
                await conn.send_json({"type": "error", "message": err})
                return

            await self.cancel_waiting_room_for(conn)
            self.remove_from_queue(conn)

            # Prune closed clients in queue
            self.queue = [q for q in self.queue if not q["conn"].closed and q["conn"].room_id is None]

            if self.queue:
                opponent_entry = self.queue.pop(0)
                opp_conn: WSConnection = opponent_entry["conn"]
                code = self._gen_room_code()
                room = GameRoom(code, mode="quick")
                room.conns = [opp_conn, conn]
                room.tokens = [opp_conn.token, conn.token]
                room.names = [opponent_entry["name"], name]
                room.decks = [opponent_entry["deck"], deck]
                room.game = TCGGame(code, room.names[0], room.decks[0], room.names[1], room.decks[1])

                opp_conn.room_id = code
                conn.room_id = code
                self.rooms[code] = room

                await opp_conn.send_json({"type": "match_found", "room_id": code, "mode": "quick", "opponent": name})
                await conn.send_json({"type": "match_found", "room_id": code, "mode": "quick", "opponent": opponent_entry["name"]})
                await self.broadcast_room_state(room)
                await self.broadcast_lobby_stats()
            else:
                self.queue.append({"conn": conn, "name": name, "deck": deck})
                await conn.send_json({"type": "queue_joined", "queue_count": len(self.queue)})
                await self.broadcast_lobby_stats()

        elif mtype == "leave_queue":
            self.remove_from_queue(conn)
            await conn.send_json({"type": "queue_left"})
            await self.broadcast_lobby_stats()

        elif mtype == "create_room":
            deck = data.get("deck", [])
            name = str(data.get("name") or conn.name).strip()[:18] or "트레이너"
            conn.name = name
            ok, err = validate_deck(deck)
            if not ok:
                await conn.send_json({"type": "error", "message": err})
                return

            self.remove_from_queue(conn)
            await self.cancel_waiting_room_for(conn)

            code = self._gen_room_code()
            room = GameRoom(code, mode="private")
            room.conns[0] = conn
            room.tokens[0] = conn.token
            room.names[0] = name
            room.decks[0] = deck
            conn.room_id = code
            self.waiting_private_rooms[code] = room

            await conn.send_json({"type": "room_created", "room_code": code})
            await self.broadcast_lobby_stats()

        elif mtype == "cancel_room":
            await self.cancel_waiting_room_for(conn)
            await conn.send_json({"type": "room_cancelled"})
            await self.broadcast_lobby_stats()

        elif mtype == "join_room":
            code = str(data.get("room_code") or "").strip().upper()
            deck = data.get("deck", [])
            name = str(data.get("name") or conn.name).strip()[:18] or "트레이너"
            conn.name = name
            ok, err = validate_deck(deck)
            if not ok:
                await conn.send_json({"type": "error", "message": err})
                return

            room = self.waiting_private_rooms.get(code)
            if not room or room.conns[0] is None or room.conns[0].closed:
                self.waiting_private_rooms.pop(code, None)
                await conn.send_json({"type": "error", "message": f"방 코드 [{code}]을(를) 찾을 수 없거나 만료되었습니다."})
                return
            if room.conns[0] is conn:
                await conn.send_json({"type": "error", "message": "자신이 만든 방에는 직접 참가할 수 없습니다. 새 탭이나 친구에게 코드를 공유해보세요!"})
                return

            self.remove_from_queue(conn)
            self.waiting_private_rooms.pop(code, None)

            room.conns[1] = conn
            room.tokens[1] = conn.token
            room.names[1] = name
            room.decks[1] = deck
            room.game = TCGGame(code, room.names[0], room.decks[0], room.names[1], room.decks[1])
            conn.room_id = code
            self.rooms[code] = room

            await room.conns[0].send_json({"type": "match_found", "room_id": code, "mode": "private", "opponent": name})
            await conn.send_json({"type": "match_found", "room_id": code, "mode": "private", "opponent": room.names[0]})
            await self.broadcast_room_state(room)
            await self.broadcast_lobby_stats()

        elif mtype == "start_ai_game":
            deck = data.get("deck", [])
            name = str(data.get("name") or conn.name).strip()[:18] or "트레이너"
            conn.name = name
            ok, err = validate_deck(deck)
            if not ok:
                await conn.send_json({"type": "error", "message": err})
                return

            self.remove_from_queue(conn)
            await self.cancel_waiting_room_for(conn)

            ai_deck_id = data.get("ai_deck_id", "random")
            difficulty = data.get("difficulty", "normal")
            chosen_preset = next((d for d in PRESET_DECKS if d["id"] == ai_deck_id), None)
            if chosen_preset is None:
                chosen_preset = random.choice(PRESET_DECKS)

            ai_titles = {
                "easy": "루키 트레이너 AI",
                "normal": "체육관 관장 AI",
                "hard": "챔피언 레드 AI",
            }
            ai_name = ai_titles.get(difficulty, "체육관 관장 AI")

            code = self._gen_room_code()
            room = GameRoom(code, mode="ai")
            room.conns = [conn, None]
            room.tokens = [conn.token, None]
            room.names = [name, ai_name]
            room.decks = [deck, list(chosen_preset["cards"])]
            room.game = TCGGame(
                code,
                name,
                deck,
                ai_name,
                room.decks[1],
                p1_is_ai=True,
                ai_difficulty=difficulty,
            )
            conn.room_id = code
            self.rooms[code] = room

            await conn.send_json({"type": "match_found", "room_id": code, "mode": "ai", "opponent": ai_name})
            await self.broadcast_room_state(room)
            await self.trigger_ai_if_needed(room)
            await self.broadcast_lobby_stats()

        elif mtype == "game_action":
            if not conn.room_id or conn.room_id not in self.rooms:
                await conn.send_json({"type": "error", "message": "현재 참여 중인 대전이 없습니다."})
                return
            room = self.rooms[conn.room_id]
            if not room.game:
                return
            pid = 0 if room.conns[0] is conn else (1 if room.conns[1] is conn else -1)
            if pid == -1:
                return

            action = data.get("action") or {}
            ok, msg = room.game.handle_action(pid, action)
            _record_room_action(room, pid, action, ok, msg)
            _save_to_archive(room)
            if not ok:
                await conn.send_json({"type": "action_error", "message": msg})
                return

            await self.broadcast_room_state(room)
            await self.trigger_ai_if_needed(room)
            if room.game.phase == "game_over":
                await self.broadcast_lobby_stats()

        elif mtype == "chat_emote":
            if not conn.room_id or conn.room_id not in self.rooms:
                return
            room = self.rooms[conn.room_id]
            pid = 0 if room.conns[0] is conn else (1 if room.conns[1] is conn else -1)
            if pid == -1:
                return
            emote_text = str(data.get("emote") or "")[:40]
            if not emote_text:
                return
            for i in (0, 1):
                c = room.conns[i]
                if c and not c.closed:
                    await c.send_json({
                        "type": "chat_emote",
                        "sender_pid": pid,
                        "sender_name": conn.name,
                        "emote": emote_text,
                    })

        elif mtype == "leave_game":
            if conn.room_id and conn.room_id in self.rooms:
                room = self.rooms[conn.room_id]
                pid = 0 if room.conns[0] is conn else (1 if room.conns[1] is conn else -1)
                if pid != -1 and room.game and room.game.phase != "game_over":
                    room.game.handle_action(pid, {"type": "surrender"})
                    await self.broadcast_room_state(room)
                if pid != -1:
                    room.conns[pid] = None
                    room.tokens[pid] = None
            conn.room_id = None
            await conn.send_json({"type": "left_game", **self.lobby_stats()})
            await self.broadcast_lobby_stats()

    async def on_disconnect(self, conn: WSConnection) -> None:
        self.clients.discard(conn)
        self.remove_from_queue(conn)
        await self.cancel_waiting_room_for(conn)

        if conn.room_id and conn.room_id in self.rooms:
            room = self.rooms[conn.room_id]
            pid = 0 if room.conns[0] is conn else (1 if room.conns[1] is conn else -1)
            if pid != -1:
                room.conns[pid] = None
                if room.game and room.game.phase != "game_over":
                    if room.game.players[1].is_ai:
                        # End singleplayer AI room cleanly on tab close if not reconnected soon
                        pass
                    else:
                        other_c = room.conns[1 - pid]
                        if other_c and not other_c.closed:
                            await other_c.send_json({
                                "type": "toast",
                                "kind": "warn",
                                "message": f"{conn.name} 님의 연결이 일시적으로 끊겼습니다 (재접속 대기 가능).",
                            })
                            await self.broadcast_room_state(room)

        await self.broadcast_lobby_stats()


HUB = GameHub()

_CATALOG_RAW_BYTES = json.dumps({"cards": CARDS, "preset_decks": PRESET_DECKS}, ensure_ascii=False).encode("utf-8")
_CATALOG_GZIP_BYTES = gzip.compress(_CATALOG_RAW_BYTES, compresslevel=6)


async def perform_hot_reload(pull_git: bool = True) -> dict:
    """
    Zero-downtime live update:
    - Existing active GameRooms keep running on their original TCGGame instances without interruption.
    - New rooms, catalog requests, and static assets immediately use the newly loaded code.
    - Connected clients receive `version_update`: lobby users refresh immediately,
      while players currently in a battle auto-refresh right after their match ends.
    """
    global CARDS, PRESET_DECKS, validate_deck, TCGGame, choose_ai_action
    global _CATALOG_RAW_BYTES, _CATALOG_GZIP_BYTES, APP_VERSION, _RELOAD_SEQ

    git_output = "skipped"
    if pull_git and (BASE_DIR / ".git").exists():
        proc = await asyncio.create_subprocess_exec(
            "git", "-C", str(BASE_DIR), "pull", "--ff-only", "origin", "main",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out_bytes, _ = await proc.communicate()
        git_output = out_bytes.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            return {"ok": False, "error": "git pull failed", "git_output": git_output}

    # Reload engine modules in dependency order (existing room.game objects remain untouched!)
    importlib.reload(_cards_mod)
    importlib.reload(_effect_mod)
    importlib.reload(_tcg_engine_mod)
    importlib.reload(_ai_player_mod)

    CARDS = _cards_mod.CARDS
    PRESET_DECKS = _cards_mod.PRESET_DECKS
    validate_deck = _cards_mod.validate_deck
    TCGGame = _tcg_engine_mod.TCGGame
    choose_ai_action = _ai_player_mod.choose_ai_action

    _CATALOG_RAW_BYTES = json.dumps({"cards": CARDS, "preset_decks": PRESET_DECKS}, ensure_ascii=False).encode("utf-8")
    _CATALOG_GZIP_BYTES = gzip.compress(_CATALOG_RAW_BYTES, compresslevel=6)

    _RELOAD_SEQ += 1
    APP_VERSION = _compute_app_version()
    await HUB.broadcast_version_update(APP_VERSION)

    stats = HUB.lobby_stats()
    return {
        "ok": True,
        "version": APP_VERSION,
        "active_games_preserved": stats["active_games"],
        "online_clients": stats["online_count"],
        "git_output": git_output,
    }


def get_mime_type(file_path: Path) -> str:
    ext = file_path.suffix.lower()
    custom = {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".ico": "image/x-icon",
    }
    if ext in custom:
        return custom[ext]
    guessed, _ = mimetypes.guess_type(str(file_path))
    return guessed or "application/octet-stream"


async def send_http_response(
    writer: asyncio.StreamWriter,
    status: str,
    content_type: str,
    body: bytes,
    extra_headers: Optional[Dict[str, str]] = None,
) -> None:
    headers = [
        f"HTTP/1.1 {status}",
        f"Content-Type: {content_type}",
        f"Content-Length: {len(body)}",
        "Cache-Control: no-store, no-cache, must-revalidate",
        "Pragma: no-cache",
        "Connection: close",
    ]
    if extra_headers:
        for k, v in extra_headers.items():
            headers.append(f"{k}: {v}")
    raw_head = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8")
    writer.write(raw_head + body)
    await writer.drain()
    writer.close()


async def handle_connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        raw_req = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
    except Exception:
        writer.close()
        return

    header_text = raw_req.decode("utf-8", errors="replace")
    lines = header_text.split("\r\n")
    if not lines or not lines[0]:
        writer.close()
        return

    parts = lines[0].split(" ")
    if len(parts) < 2:
        writer.close()
        return
    method, raw_target = parts[0].upper(), parts[1]
    parsed = urlparse(raw_target)
    path = unquote(parsed.path)

    headers: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    # Check WebSocket Upgrade
    if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
        ws_key = headers.get("sec-websocket-key", "")
        if not ws_key:
            await send_http_response(writer, "400 Bad Request", "text/plain; charset=utf-8", b"Missing Sec-WebSocket-Key")
            return

        accept_val = base64.b64encode(
            hashlib.sha1((ws_key + WS_GUID).encode("utf-8")).digest()
        ).decode("ascii")

        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_val}\r\n\r\n"
        ).encode("utf-8")
        writer.write(handshake)
        await writer.drain()

        conn = WSConnection(reader, writer)
        HUB.clients.add(conn)
        try:
            while not conn.closed:
                raw_msg = await conn.recv_message()
                if raw_msg is None:
                    break
                try:
                    payload = json.loads(raw_msg)
                    if isinstance(payload, dict):
                        await HUB.handle_ws_message(conn, payload)
                except json.JSONDecodeError:
                    await conn.send_json({"type": "error", "message": "잘못된 메시지 형식입니다."})
        finally:
            await HUB.on_disconnect(conn)
            await conn.close()
        return

    # HTTP REST API
    if method == "GET" and path == "/api/catalog":
        if "gzip" in headers.get("accept-encoding", ""):
            await send_http_response(
                writer,
                "200 OK",
                "application/json; charset=utf-8",
                _CATALOG_GZIP_BYTES,
                {"Content-Encoding": "gzip"},
            )
        else:
            await send_http_response(writer, "200 OK", "application/json; charset=utf-8", _CATALOG_RAW_BYTES)
        return

    if method in ("GET", "HEAD") and path == "/healthz":
        await send_http_response(writer, "200 OK", "text/plain; charset=utf-8", b"" if method == "HEAD" else b"ok")
        return

    if method == "GET" and path == "/api/status":
        payload = json.dumps(HUB.lobby_stats(), ensure_ascii=False).encode("utf-8")
        await send_http_response(writer, "200 OK", "application/json; charset=utf-8", payload)
        return

    if method == "GET" and path == "/api/battle-logs":
        qs = parse_qs(parsed.query)
        room_filter = (qs.get("room", [""])[0]).strip().upper()
        active_snaps = [_archive_room_snapshot(r) for r in HUB.rooms.values()]
        seen_ids = {s["room_id"] for s in active_snaps}
        all_snaps = active_snaps + [s for s in reversed(BATTLE_LOG_ARCHIVE) if s["room_id"] not in seen_ids]
        if room_filter:
            matched = [s for s in all_snaps if s["room_id"].upper() == room_filter]
            body = json.dumps({"version": APP_VERSION, "room": matched[0] if matched else None}, ensure_ascii=False).encode("utf-8")
        else:
            summaries = [
                {
                    "room_id": s["room_id"],
                    "mode": s["mode"],
                    "players": s["players"],
                    "phase": s["phase"],
                    "turn_number": s["turn_number"],
                    "total_actions": s["total_actions"],
                    "error_count": s["error_count"],
                    "errors": s["errors"][-10:],
                }
                for s in all_snaps[:20]
            ]
            body = json.dumps({"version": APP_VERSION, "battles": summaries}, ensure_ascii=False).encode("utf-8")
        await send_http_response(writer, "200 OK", "application/json; charset=utf-8", body)
        return

    if method == "POST" and path == "/api/admin/hot-reload":
        expected_token = os.environ.get("ADMIN_RELOAD_TOKEN", "").strip()
        qs = parse_qs(parsed.query)
        provided_token = (
            headers.get("authorization", "").removeprefix("Bearer ").strip()
            or (qs.get("token", [""])[0]).strip()
        )
        peer = writer.get_extra_info("peername")
        is_local = isinstance(peer, tuple) and peer[0] in ("127.0.0.1", "::1")

        if expected_token:
            if provided_token != expected_token:
                await send_http_response(
                    writer,
                    "403 Forbidden",
                    "application/json; charset=utf-8",
                    json.dumps({"ok": False, "error": "Invalid reload token"}).encode("utf-8"),
                )
                return
        elif not is_local:
            await send_http_response(
                writer,
                "403 Forbidden",
                "application/json; charset=utf-8",
                json.dumps({"ok": False, "error": "Set ADMIN_RELOAD_TOKEN env var for remote hot-reload"}).encode("utf-8"),
            )
            return

        pull_git = qs.get("pull", ["1"])[0] != "0"
        result = await perform_hot_reload(pull_git=pull_git)
        status_code = "200 OK" if result.get("ok") else "500 Internal Server Error"
        await send_http_response(
            writer,
            status_code,
            "application/json; charset=utf-8",
            json.dumps(result, ensure_ascii=False).encode("utf-8"),
        )
        return

    # Serve Static Files
    if method not in ("GET", "HEAD"):
        await send_http_response(writer, "405 Method Not Allowed", "text/plain; charset=utf-8", b"Method Not Allowed")
        return

    rel_path = "index.html" if path in ("/", "") else path.lstrip("/")
    target_file = (STATIC_DIR / rel_path).resolve()

    if not str(target_file).startswith(str(STATIC_DIR.resolve())) or not target_file.is_file():
        await send_http_response(writer, "404 Not Found", "text/plain; charset=utf-8", b"Not Found")
        return

    body = target_file.read_bytes()
    # Automatic version cache-busting for index.html and ES module JS imports so players ALWAYS get fresh code!
    if rel_path == "index.html":
        txt = body.decode("utf-8")
        txt = txt.replace('href="/css/styles.css"', f'href="/css/styles.css?v={APP_VERSION}"')
        txt = txt.replace('src="/js/app.js"', f'src="/js/app.js?v={APP_VERSION}"')
        body = txt.encode("utf-8")
    elif rel_path.startswith("js/") and rel_path.endswith(".js"):
        txt = body.decode("utf-8")
        for mod_name in ("battleUI.js", "cardRenderer.js", "deckBuilder.js", "sound.js"):
            txt = txt.replace(f'from "./{mod_name}"', f'from "./{mod_name}?v={APP_VERSION}"')
        body = txt.encode("utf-8")

    await send_http_response(writer, "200 OK", get_mime_type(target_file), b"" if method == "HEAD" else body)


async def main() -> None:
    env_port = os.environ.get("PORT")
    default_host = "0.0.0.0" if env_port else "127.0.0.1"
    default_port = int(env_port) if env_port else 8765

    parser = argparse.ArgumentParser(description="Pokémon TCG Online Multiplayer Server")
    parser.add_argument("--host", default=default_host, help="Bind host (use 0.0.0.0 for LAN/Cloud)")
    parser.add_argument("--port", type=int, default=default_port, help="Bind port")
    args = parser.parse_args()

    server = await asyncio.start_server(handle_connection, args.host, args.port)
    addrs = ", ".join(str(sock.getsockname()) for sock in (server.sockets or []))
    print(f"⚡ Pokémon TCG Online 서버가 실행되었습니다! http://{args.host}:{args.port} ({addrs})", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.")
