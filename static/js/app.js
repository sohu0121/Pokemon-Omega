// Main Entry Point — Coordinates WebSocket Network, Lobby, 60-Card Deck Builder & Battle UI

import { BattleUI } from "./battleUI.js";
import { escapeHtml, getCardLang, setCardLang } from "./cardRenderer.js";
import { DeckManager } from "./deckBuilder.js";
import { sfx } from "./sound.js";

const SESSION_TOKEN_KEY = "ptcg_session_token_v1";
const TRAINER_NAME_KEY = "ptcg_trainer_name_v1";

class PokemonTCGApp {
  constructor() {
    this.catalog = { cards: {}, preset_decks: [] };
    this.deckManager = null;
    this.battleUI = null;

    this.ws = null;
    this.inBattle = false;
    this.queueInterval = null;
    this.queueStartAt = 0;
    this.currentWaitingCode = null;
    this.serverVersion = null;
    this.pendingReloadAfterBattle = false;
  }

  async init() {
    this._setupModalsAndNav();
    this._restoreTrainerName();
    this._updateSoundButton();

    try {
      const res = await fetch("/api/catalog");
      this.catalog = await res.json();
    } catch (err) {
      this.showToast("카드 카탈로그를 불러오지 못했습니다.", "error");
      return;
    }

    this.deckManager = new DeckManager(
      this.catalog.cards,
      this.catalog.preset_decks,
      () => this._refreshLobbyDeckDropdowns(),
      (msg, kind) => this.showToast(msg, kind)
    );

    this.battleUI = new BattleUI(
      this.catalog.cards,
      (action) => this.sendWS({ type: "game_action", action }),
      (emote) => this.sendWS({ type: "chat_emote", emote }),
      () => this._leaveBattleToLobby(),
      (msg, kind) => this.showToast(msg, kind)
    );

    this._refreshLobbyDeckDropdowns();
    this._populateAIDeckDropdown();
    this.deckManager.renderAll();
    this._bindLobbyControls();
    this._checkUrlRoomParam();
    this.connectWebSocket();
  }

  showToast(message, kind = "info") {
    const container = document.getElementById("toast-container");
    const div = document.createElement("div");
    div.className = `toast ${kind}`;
    div.textContent = message;
    container.appendChild(div);
    setTimeout(() => {
      div.style.opacity = "0";
      div.style.transition = "opacity 0.25s ease";
      setTimeout(() => div.remove(), 260);
    }, 3400);
  }

  switchScreen(screenName) {
    if (this.inBattle && screenName !== "battle") {
      this.showToast("대전 중에는 먼저 대전을 종료해야 다른 화면으로 이동할 수 있습니다.", "warn");
      return;
    }
    document.querySelectorAll(".screen").forEach((el) => el.classList.remove("active"));
    const target = document.getElementById(`screen-${screenName}`);
    if (target) target.classList.add("active");

    document.querySelectorAll("#main-nav .nav-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.screen === screenName);
    });

    document.getElementById("main-nav").style.visibility = screenName === "battle" ? "hidden" : "visible";
  }

  _setupModalsAndNav() {
    document.getElementById("main-nav").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-screen]");
      if (!btn) return;
      sfx.click();
      this.switchScreen(btn.dataset.screen);
    });

    document.getElementById("brand-logo").addEventListener("click", () => {
      if (!this.inBattle) this.switchScreen("lobby");
    });

    document.getElementById("btn-close-card-modal").addEventListener("click", () => {
      document.getElementById("modal-card-detail").classList.add("hidden");
    });

    document.getElementById("modal-card-detail").addEventListener("click", (e) => {
      if (e.target.id === "modal-card-detail") {
        e.currentTarget.classList.add("hidden");
      }
    });

    document.getElementById("btn-sound-toggle").addEventListener("click", () => {
      sfx.toggle();
      this._updateSoundButton();
      this._syncSettingsModalUI();
    });

    // Game Settings Modal (Card Language KO / EN + Sound)
    const settingsModal = document.getElementById("modal-settings");
    document.getElementById("btn-open-settings").addEventListener("click", () => {
      sfx.click();
      this._syncSettingsModalUI();
      settingsModal.classList.remove("hidden");
    });
    document.getElementById("btn-close-settings").addEventListener("click", () => {
      settingsModal.classList.add("hidden");
    });
    settingsModal.addEventListener("click", (e) => {
      if (e.target.id === "modal-settings") settingsModal.classList.add("hidden");
    });

    document.querySelectorAll("[data-set-card-lang]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const lang = btn.dataset.setCardLang;
        if (getCardLang() === lang) return;
        setCardLang(lang);
        sfx.click();
        this._syncSettingsModalUI();
        this.deckManager?.renderCatalogPage(true);
        if (this.battleUI?.state) {
          this.battleUI.render(this.battleUI.state, true);
        }
        this.showToast(
          lang === "ko"
            ? "🇰🇷 카드 이미지 언어가 [한글판]으로 변경되었습니다!"
            : "🇺🇸 카드 이미지 언어가 [영어판 (English)]으로 변경되었습니다!",
          "success"
        );
      });
    });

    document.getElementById("chk-settings-sound").addEventListener("change", (e) => {
      if (sfx.enabled !== e.target.checked) {
        sfx.toggle();
        this._updateSoundButton();
      }
    });
  }

  _syncSettingsModalUI() {
    const lang = getCardLang();
    document.querySelectorAll("[data-set-card-lang]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.setCardLang === lang);
    });
    const chk = document.getElementById("chk-settings-sound");
    if (chk) chk.checked = sfx.enabled;
  }

  _updateSoundButton() {
    document.getElementById("btn-sound-toggle").textContent = sfx.enabled ? "🔊" : "🔇";
  }

  _restoreTrainerName() {
    const saved = localStorage.getItem(TRAINER_NAME_KEY);
    const input = document.getElementById("input-trainer-name");
    if (saved) input.value = saved;
    else input.value = `트레이너${Math.floor(100 + Math.random() * 900)}`;

    input.addEventListener("change", () => {
      const val = input.value.trim() || "트레이너";
      input.value = val;
      localStorage.setItem(TRAINER_NAME_KEY, val);
    });
  }

  _getTrainerName() {
    const val = (document.getElementById("input-trainer-name").value || "").trim() || "트레이너";
    localStorage.setItem(TRAINER_NAME_KEY, val);
    return val;
  }

  _refreshLobbyDeckDropdowns() {
    const sel = document.getElementById("select-active-deck");
    const descEl = document.getElementById("selected-deck-desc");
    const all = this.deckManager.getAllDecks();
    const active = this.deckManager.getActiveDeck();

    sel.innerHTML = all
      .map(
        (d) =>
          `<option value="${escapeHtml(d.id)}" ${d.id === active?.id ? "selected" : ""}>${
            d.isPreset ? "⭐ [프리셋] " : "🛠️ [내 덱] "
          }${escapeHtml(d.name)} (${d.cards.length}장)</option>`
      )
      .join("");

    if (active) {
      descEl.textContent = active.description || "60장 정통 포켓몬 TCG 덱입니다.";
    }
  }

  _populateAIDeckDropdown() {
    const sel = document.getElementById("select-ai-deck");
    let html = `<option value="random">🎲 랜덤 프리셋 테마 덱</option>`;
    for (const d of this.catalog.preset_decks) {
      html += `<option value="${escapeHtml(d.id)}">${escapeHtml(d.name)}</option>`;
    }
    sel.innerHTML = html;
  }

  _checkUrlRoomParam() {
    const params = new URLSearchParams(window.location.search);
    const room = params.get("room");
    if (room) {
      document.getElementById("input-room-code").value = room.trim().toUpperCase().slice(0, 6);
      this.showToast(`초대 코드 [${room.toUpperCase()}]가 입력되었습니다. [참가] 버튼을 눌러 입장하세요!`, "info");
    }
  }

  _bindLobbyControls() {
    document.getElementById("select-active-deck").addEventListener("change", (e) => {
      this.deckManager.setActiveDeckId(e.target.value);
      this._refreshLobbyDeckDropdowns();
    });

    document.getElementById("btn-goto-deckbuilder").addEventListener("click", () => {
      this.deckManager._loadDeckIntoEditor(this.deckManager.activeDeckId);
      this.deckManager.renderAll();
      this.switchScreen("deckbuilder");
    });

    // 1. Quick Matchmaking Queue
    document.getElementById("btn-join-queue").addEventListener("click", () => {
      const deck = this._getValidatedActiveDeckCards();
      if (!deck) return;
      sfx.click();
      this.sendWS({ type: "join_queue", name: this._getTrainerName(), deck });
    });

    document.getElementById("btn-leave-queue").addEventListener("click", () => {
      sfx.click();
      this.sendWS({ type: "leave_queue" });
    });

    // 2. Private Room Create / Join
    document.getElementById("btn-create-room").addEventListener("click", () => {
      const deck = this._getValidatedActiveDeckCards();
      if (!deck) return;
      sfx.click();
      this.sendWS({ type: "create_room", name: this._getTrainerName(), deck });
    });

    document.getElementById("btn-cancel-room").addEventListener("click", () => {
      sfx.click();
      this.sendWS({ type: "cancel_room" });
    });

    document.getElementById("btn-join-room").addEventListener("click", () => {
      const code = (document.getElementById("input-room-code").value || "").trim().toUpperCase();
      if (code.length < 4) {
        this.showToast("6자리 방 코드를 입력해주세요.", "warn");
        return;
      }
      const deck = this._getValidatedActiveDeckCards();
      if (!deck) return;
      sfx.click();
      this.sendWS({ type: "join_room", room_code: code, name: this._getTrainerName(), deck });
    });

    document.getElementById("btn-copy-code").addEventListener("click", async () => {
      if (!this.currentWaitingCode) return;
      try {
        await navigator.clipboard.writeText(this.currentWaitingCode);
        this.showToast(`방 코드 [${this.currentWaitingCode}] 복사 완료!`, "success");
      } catch {
        prompt("방 코드를 복사하세요:", this.currentWaitingCode);
      }
    });

    document.getElementById("btn-copy-link").addEventListener("click", async () => {
      if (!this.currentWaitingCode) return;
      const url = `${window.location.origin}/?room=${this.currentWaitingCode}`;
      try {
        await navigator.clipboard.writeText(url);
        this.showToast("초대 링크가 클립보드에 복사되었습니다!", "success");
      } catch {
        prompt("초대 링크를 복사하세요:", url);
      }
    });

    // 3. Singleplayer AI Battle
    document.getElementById("btn-start-ai").addEventListener("click", () => {
      const deck = this._getValidatedActiveDeckCards();
      if (!deck) return;
      const difficulty = document.getElementById("select-ai-difficulty").value;
      const aiDeckId = document.getElementById("select-ai-deck").value;
      sfx.cardPlay();
      this.sendWS({
        type: "start_ai_game",
        name: this._getTrainerName(),
        deck,
        difficulty,
        ai_deck_id: aiDeckId,
      });
    });
  }

  _getValidatedActiveDeckCards() {
    const active = this.deckManager.getActiveDeck();
    if (!active) {
      this.showToast("출전할 덱을 먼저 선택해주세요.", "error");
      return null;
    }
    const check = this.deckManager.validateDeckClient(active.cards);
    if (!check.ok) {
      this.showToast(`선택한 덱 출전 불가: ${check.reason}`, "error");
      return null;
    }
    return active.cards;
  }

  _setQueueSearchingUI(searching) {
    document.getElementById("queue-idle-box").classList.toggle("hidden", searching);
    document.getElementById("queue-searching-box").classList.toggle("hidden", !searching);
    if (this.queueInterval) {
      clearInterval(this.queueInterval);
      this.queueInterval = null;
    }
    if (searching) {
      this.queueStartAt = Date.now();
      const timerEl = document.getElementById("queue-timer");
      timerEl.textContent = "00:00";
      this.queueInterval = setInterval(() => {
        const sec = Math.floor((Date.now() - this.queueStartAt) / 1000);
        const mm = String(Math.floor(sec / 60)).padStart(2, "0");
        const ss = String(sec % 60).padStart(2, "0");
        timerEl.textContent = `${mm}:${ss}`;
      }, 1000);
    }
  }

  _setRoomWaitingUI(code) {
    this.currentWaitingCode = code;
    const waiting = Boolean(code);
    document.getElementById("room-idle-box").classList.toggle("hidden", waiting);
    document.getElementById("room-waiting-box").classList.toggle("hidden", !waiting);
    if (code) {
      document.getElementById("display-room-code").textContent = code;
    }
  }

  _leaveBattleToLobby() {
    this.sendWS({ type: "leave_game" });
    this.inBattle = false;
    if (this.pendingReloadAfterBattle) {
      this.pendingReloadAfterBattle = false;
      this.showToast("🔄 최신 업데이트를 적용합니다...", "info");
      setTimeout(() => window.location.reload(), 400);
      return;
    }
    this.switchScreen("lobby");
  }

  _handleVersionChange(newVersion) {
    if (!newVersion) return;
    if (!this.serverVersion) {
      this.serverVersion = newVersion;
      return;
    }
    if (this.serverVersion === newVersion) return;
    this.serverVersion = newVersion;

    if (this.inBattle) {
      if (!this.pendingReloadAfterBattle) {
        this.pendingReloadAfterBattle = true;
        this.showToast("🔄 새 업데이트가 적용되었습니다. 현재 대전 종료 후 자동으로 반영됩니다!", "info");
      }
    } else {
      this.showToast("🔄 새 업데이트가 적용되어 최신 버전으로 자동 새로고침합니다...", "success");
      setTimeout(() => window.location.reload(), 1200);
    }
  }

  // =========================================================================
  // WebSocket Client
  // =========================================================================
  connectWebSocket() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws`;
    const dot = document.getElementById("conn-dot");
    const label = document.getElementById("conn-label");

    this.ws = new WebSocket(wsUrl);

    this.ws.addEventListener("open", () => {
      dot.className = "conn-dot online";
      label.textContent = "온라인";
      const existingToken = sessionStorage.getItem(SESSION_TOKEN_KEY) || "";
      this.sendWS({
        type: "hello",
        name: this._getTrainerName(),
        token: existingToken,
      });
    });

    this.ws.addEventListener("message", (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        this._handleServerMessage(msg);
      } catch (err) {
        console.error("WS parse error", err);
      }
    });

    this.ws.addEventListener("close", () => {
      dot.className = "conn-dot offline";
      label.textContent = "재연결 중...";
      this._setQueueSearchingUI(false);
      setTimeout(() => this.connectWebSocket(), 2000);
    });
  }

  sendWS(payload) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
    } else {
      this.showToast("서버와 연결 중입니다. 잠시 후 다시 시도해주세요.", "warn");
    }
  }

  _updateStats(msg) {
    if (typeof msg.online_count === "number") {
      document.getElementById("stat-online").textContent = msg.online_count;
    }
    if (typeof msg.queue_count === "number") {
      document.getElementById("stat-queue").textContent = msg.queue_count;
    }
  }

  _handleServerMessage(msg) {
    switch (msg.type) {
      case "welcome":
        if (msg.token) sessionStorage.setItem(SESSION_TOKEN_KEY, msg.token);
        this._updateStats(msg);
        if (msg.version) this._handleVersionChange(msg.version);
        break;

      case "version_update":
        if (msg.version) this._handleVersionChange(msg.version);
        break;

      case "lobby_stats":
        this._updateStats(msg);
        break;

      case "queue_joined":
        this._setRoomWaitingUI(null);
        this._setQueueSearchingUI(true);
        this._updateStats(msg);
        break;

      case "queue_left":
        this._setQueueSearchingUI(false);
        break;

      case "room_created":
        this._setQueueSearchingUI(false);
        this._setRoomWaitingUI(msg.room_code);
        this.showToast(`방 코드 [${msg.room_code}]가 생성되었습니다!`, "success");
        break;

      case "room_cancelled":
        this._setRoomWaitingUI(null);
        break;

      case "match_found":
        this._setQueueSearchingUI(false);
        this._setRoomWaitingUI(null);
        this.inBattle = true;
        sfx.cardPlay();
        this.showToast(`⚔️ [${msg.opponent}] 님과 매칭되었습니다!`, "success");
        this.switchScreen("battle");
        break;

      case "game_state":
        if (!this.inBattle) {
          this.inBattle = true;
          this.switchScreen("battle");
        }
        this.battleUI.render(msg.state);
        break;

      case "action_error":
        this.showToast(msg.message, "warn");
        break;

      case "error":
        this.showToast(msg.message, "error");
        break;

      case "toast":
        this.showToast(msg.message, msg.kind || "info");
        break;

      case "chat_emote":
        this.battleUI.showEmoteBubble(msg.sender_name, msg.emote);
        break;

      case "left_game":
        this.inBattle = false;
        this._updateStats(msg);
        if (this.pendingReloadAfterBattle) {
          this.pendingReloadAfterBattle = false;
          this.showToast("🔄 최신 업데이트를 적용합니다...", "info");
          setTimeout(() => window.location.reload(), 400);
          return;
        }
        this.switchScreen("lobby");
        break;
    }
  }
}

window.addEventListener("DOMContentLoaded", () => {
  const app = new PokemonTCGApp();
  app.init();
});
