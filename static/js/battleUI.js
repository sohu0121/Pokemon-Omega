// Offline-Identical Vertical Tabletop Battlefield UI for H · I · J Standard Pokémon TCG
// Features:
// - Flicker-free keyed DOM reconciliation (zero <img> teardown during AI/opponent turns)
// - Smooth pointer-based Drag & Drop from Hand to Bench / Active / Pokémon / Stadium / Field
// - Side 6-card physical Prize Zones with authentic Pokémon card-back visuals
// - Instant KO / EN official card image switching

import {
  canPayAttackCostClient,
  effectiveEnergyProvidesClient,
  escapeHtml,
  getCardImageUrl,
  openCardDetailModal,
  renderCardImageTag,
  renderCostIcons,
  renderScanCardTileHTML,
  STATUS_KO,
  TYPE_ICONS,
} from "./cardRenderer.js";
import { sfx } from "./sound.js";

const CARD_BACK_SRC = "/img/card-back.svg";

export class BattleUI {
  constructor(catalogCards, sendAction, sendEmote, onLeaveToLobby, showToast) {
    this.cards = catalogCards;
    this.sendAction = sendAction;
    this.sendEmote = sendEmote;
    this.onLeaveToLobby = onLeaveToLobby;
    this.showToast = showToast;

    this.state = null;
    this.lastEventSeq = 0;
    this.targeting = null; // { mode: "retreat"|"attach_energy"|"attach_tool"|"evolve", hand_uid, card_id, validTargets: Set }
    this.discardSelection = new Set();
    this.prizeSelection = new Set();
    this.fieldEnergySelection = new Set();
    this._turnSplashTimer = null;

    // Pointer-based Drag & Drop state
    this.drag = null; // { handUid, cardId, card, startX, startY, active, ghostEl, dropMode, validSlots: Set, sourceEl }
    this._suppressClickUntil = 0;

    // Diff caches to avoid redundant DOM churn
    this._lastLogSig = "";
    this._lastCmdSig = "";
    this._lastPromptSig = "";

    this._bindEvents();
    this._initDragAndDrop();
  }

  _bindEvents() {
    document.getElementById("btn-cancel-targeting").addEventListener("click", () => {
      this.clearTargeting();
    });

    document.getElementById("btn-view-my-discard").addEventListener("click", () => {
      if (this.state) this.openPileViewer("내 트래쉬 목록", this.state.me.discard);
    });

    document.getElementById("btn-view-opp-discard").addEventListener("click", () => {
      if (this.state) this.openPileViewer(`${this.state.opponent.name} 님의 트래쉬 목록`, this.state.opponent.discard);
    });

    document.getElementById("my-discard-zone").addEventListener("click", () => {
      if (this.state) {
        sfx.click();
        this.openPileViewer("내 트래쉬 목록", this.state.me.discard);
      }
    });

    document.getElementById("opp-discard-zone").addEventListener("click", () => {
      if (this.state) {
        sfx.click();
        this.openPileViewer(`${this.state.opponent.name} 님의 트래쉬 목록`, this.state.opponent.discard);
      }
    });

    document.getElementById("btn-close-pile-modal").addEventListener("click", () => {
      document.getElementById("modal-pile-viewer").classList.add("hidden");
    });

    document.getElementById("btn-surrender").addEventListener("click", () => {
      if (!this.state) return;
      if (this.state.phase === "game_over") {
        this.onLeaveToLobby();
        return;
      }
      if (confirm("정말 항복을 선언하고 로비로 나가시겠습니까?")) {
        this.sendAction({ type: "surrender" });
      }
    });

    document.getElementById("btn-back-to-lobby").addEventListener("click", () => {
      document.getElementById("modal-game-over").classList.add("hidden");
      this.onLeaveToLobby();
    });

    document.querySelectorAll(".emote-btn").forEach((btn) => {
      btn.addEventListener("click", () => this.sendEmote(btn.dataset.emote));
    });

    // Stadium slot clicks (inspect or activate stadium effect)
    document.getElementById("stadium-slot").addEventListener("click", (e) => {
      const useBtn = e.target.closest("[data-use-stadium]");
      if (useBtn) {
        e.stopPropagation();
        sfx.cardPlay();
        this.sendAction({ type: "use_stadium" });
        return;
      }
      const cardEl = e.target.closest("[data-card-id]");
      if (cardEl && this.cards[cardEl.dataset.cardId]) {
        openCardDetailModal(this.cards[cardEl.dataset.cardId]);
      }
    });

    // Delegate clicks on My Active & My Bench
    const handleOwnSlotClick = (e) => {
      if (Date.now() < this._suppressClickUntil) return;

      const abBtn = e.target.closest("[data-use-ability]");
      if (abBtn) {
        e.stopPropagation();
        const [source, abIdx] = abBtn.dataset.useAbility.split("|");
        sfx.click();
        this.sendAction({ type: "use_ability", source, ability_index: parseInt(abIdx || "0", 10) });
        return;
      }

      const fossilBtn = e.target.closest("[data-discard-fossil]");
      if (fossilBtn) {
        e.stopPropagation();
        this.sendAction({ type: "discard_fossil", target: fossilBtn.dataset.discardFossil });
        return;
      }

      const toolBadge = e.target.closest("[data-tool-cid]");
      if (toolBadge && !this.targeting) {
        e.stopPropagation();
        openCardDetailModal(this.cards[toolBadge.dataset.toolCid]);
        return;
      }

      const slotEl = e.target.closest("[data-own-slot]");
      if (!slotEl || !this.state) return;
      const slotKey = slotEl.dataset.ownSlot;

      if (this.state.phase === "setup" && !this.state.me.setup_ready) {
        sfx.click();
        this.sendAction({ type: "setup_return_pokemon", target: slotKey });
        return;
      }

      if (this.targeting) {
        if (!this.targeting.validTargets.has(slotKey)) {
          this.showToast("선택할 수 없는 대상입니다.", "warn");
          return;
        }
        const t = this.targeting;
        this.clearTargeting(false);
        if (t.mode === "retreat" && slotKey.startsWith("bench:")) {
          const benchIdx = parseInt(slotKey.split(":")[1], 10);
          sfx.cardPlay();
          this.sendAction({ type: "retreat", bench_index: benchIdx });
        } else if (t.mode === "attach_energy") {
          sfx.energy();
          this.sendAction({ type: "attach_energy", hand_uid: t.hand_uid, target: slotKey });
        } else if (t.mode === "attach_tool") {
          sfx.cardPlay();
          this.sendAction({ type: "attach_tool", hand_uid: t.hand_uid, target: slotKey });
        } else if (t.mode === "evolve") {
          sfx.evolve();
          this.sendAction({ type: "evolve", hand_uid: t.hand_uid, target: slotKey });
        }
        return;
      }

      const cid = slotEl.dataset.cardId;
      if (cid && this.cards[cid]) openCardDetailModal(this.cards[cid]);
    };

    document.getElementById("my-active-slot").addEventListener("click", handleOwnSlotClick);
    document.getElementById("my-bench-row").addEventListener("click", handleOwnSlotClick);

    const handleOppInspect = (e) => {
      const toolBadge = e.target.closest("[data-tool-cid]");
      if (toolBadge) {
        e.stopPropagation();
        openCardDetailModal(this.cards[toolBadge.dataset.toolCid]);
        return;
      }
      const slotEl = e.target.closest("[data-card-id]");
      if (slotEl && this.cards[slotEl.dataset.cardId]) {
        openCardDetailModal(this.cards[slotEl.dataset.cardId]);
      }
    };
    document.getElementById("opp-active-slot").addEventListener("click", handleOppInspect);
    document.getElementById("opp-bench-row").addEventListener("click", handleOppInspect);

    document.getElementById("my-hand-tray").addEventListener("click", (e) => {
      if (Date.now() < this._suppressClickUntil) return;
      const zoomEl = e.target.closest("[data-zoom-card]");
      if (zoomEl) {
        e.stopPropagation();
        openCardDetailModal(this.cards[zoomEl.dataset.zoomCard]);
        return;
      }
      const wrap = e.target.closest("[data-hand-uid]");
      if (!wrap || !this.state) return;
      const card = this.cards[wrap.dataset.cardId];
      if (!card) return;
      if (!this.state.is_my_turn && this.state.phase !== "setup") {
        openCardDetailModal(card);
        return;
      }
      // Gentle guidance toast so players know to drag onto the playmat!
      this._showDragHintForCard(card);
    });

    document.getElementById("screen-battle").addEventListener("contextmenu", (e) => {
      const cardEl = e.target.closest("[data-card-id]");
      if (cardEl && this.cards[cardEl.dataset.cardId]) {
        e.preventDefault();
        openCardDetailModal(this.cards[cardEl.dataset.cardId]);
      }
    });
  }

  // =========================================================================
  // SMOOTH POINTER-BASED DRAG & DROP SYSTEM
  // =========================================================================
  _initDragAndDrop() {
    const handTray = document.getElementById("my-hand-tray");

    handTray.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return; // Left-click / primary touch only
      if (e.target.closest("[data-zoom-card]")) return;
      const wrap = e.target.closest("[data-hand-uid]");
      if (!wrap || !this.state) return;
      if (this.state.phase !== "setup" && !this.state.is_my_turn) return;
      if (this.state.phase === "setup" && this.state.me.setup_ready) return;

      const uid = wrap.dataset.handUid;
      const cid = wrap.dataset.cardId;
      const card = this.cards[cid];
      if (!card) return;

      this.drag = {
        handUid: uid,
        cardId: cid,
        card,
        startX: e.clientX,
        startY: e.clientY,
        active: false,
        ghostEl: null,
        sourceEl: wrap,
        dropPlan: null,
      };
    });

    window.addEventListener("pointermove", (e) => {
      if (!this.drag) return;
      const dx = e.clientX - this.drag.startX;
      const dy = e.clientY - this.drag.startY;

      if (!this.drag.active) {
        if (Math.hypot(dx, dy) < 6) return;
        this._beginDragVisual(e.clientX, e.clientY);
      }

      if (this.drag.ghostEl) {
        this.drag.ghostEl.style.left = `${e.clientX}px`;
        this.drag.ghostEl.style.top = `${e.clientY}px`;
      }
      this._updateDragHover(e.clientX, e.clientY);
    });

    window.addEventListener("pointerup", (e) => {
      if (!this.drag) return;
      const d = this.drag;
      this.drag = null;

      if (d.active) {
        this._suppressClickUntil = Date.now() + 180;
        this._completeDrop(d, e.clientX, e.clientY);
        this._cleanupDragVisual(d);
      }
    });

    window.addEventListener("pointercancel", () => {
      if (!this.drag) return;
      const d = this.drag;
      this.drag = null;
      if (d.active) this._cleanupDragVisual(d);
    });
  }

  _computeDropPlan(card) {
    const state = this.state;
    if (!state) return { allowed: false, reason: "" };

    // 1. Setup Phase: Basic Pokémon -> Active or Bench
    if (state.phase === "setup") {
      if (state.me.setup_ready) return { allowed: false, reason: "이미 준비 완료 상태입니다." };
      if (card.category === "pokemon" && (card.abilities || []).some((a) => a.en_name === "Explosiveness")) {
        return { allowed: true, kind: "setup_basic", validSlots: new Set(["active"]), activeOnly: true };
      }
      if (card.category !== "pokemon" || card.stage !== "basic") {
        return { allowed: false, reason: "오프닝 준비 단계에서는 기본 포켓몬만 배틀필드·벤치에 드래그해 배치할 수 있습니다." };
      }
      return { allowed: true, kind: "setup_basic", validSlots: new Set(["active", "bench"]) };
    }

    if (!state.is_my_turn) return { allowed: false, reason: "상대방의 차례입니다." };

    // 2. Main Phase — Basic Pokémon -> Bench
    if (card.category === "pokemon" && card.stage === "basic") {
      const maxB = state.me.max_bench || 5;
      if (state.me.bench.length >= maxB) {
        return { allowed: false, reason: `벤치가 가득 찼습니다 (최대 ${maxB}마리).` };
      }
      return { allowed: true, kind: "basic_bench", validSlots: new Set(["bench"]) };
    }

    // 3. Evolution Pokémon -> Eligible Pre-evolution Pokémon on Active / Bench
    if (card.category === "pokemon" && (card.stage === "stage1" || card.stage === "stage2")) {
      if (state.turn_number <= 2) {
        return { allowed: false, reason: "양 플레이어의 첫 번째 차례에는 포켓몬을 진화시킬 수 없습니다." };
      }
      const forestActive = Boolean(
        state.stadium &&
          (state.stadium.en_name === "Forest of Vitality" ||
            this.cards[state.stadium.card_id]?.en_name === "Forest of Vitality")
      );
      const canEvoSlot = (sl) =>
        sl.en_name === card.evolves_from &&
        (sl.entered_turn < state.turn_number || (forestActive && sl.type === "Grass" && card.type === "Grass"));
      const valid = new Set();
      if (state.me.active && canEvoSlot(state.me.active)) {
        valid.add("active");
      }
      state.me.bench.forEach((b, idx) => {
        if (canEvoSlot(b)) {
          valid.add(`bench:${idx}`);
        }
      });
      const handBench =
        (card.abilities || []).some((a) => a.en_name === "Emergency Rotation" || a.en_name === "Excited Dive") &&
        state.me.bench.length < (state.me.max_bench || 5);
      if (handBench && !valid.size) {
        return { allowed: true, kind: "basic_bench", validSlots: new Set(["bench"]) };
      }
      if (handBench) {
        return { allowed: true, kind: "evolve", validSlots: valid, benchAlso: true };
      }
      if (!valid.size) {
        return {
          allowed: false,
          reason: `진화 가능한 [${card.evolves_from_name}]이(가) 필드에 없거나 이번 차례에 내보낸 포켓몬입니다.`,
        };
      }
      return { allowed: true, kind: "evolve", validSlots: valid };
    }

    // 4. Energy -> Any own Pokémon (Team Rocket's Energy restricted to Team Rocket's Pokémon)
    if (card.category === "energy") {
      if (state.turn_flags.energy_attached) {
        return { allowed: false, reason: "에너지는 자신의 차례에 패에서 1장만 붙일 수 있습니다." };
      }
      const valid = new Set();
      const trOnly = card.en_name === "Team Rocket's Energy";
      if (state.me.active && (!trOnly || state.me.active.owner === "Team Rocket")) valid.add("active");
      state.me.bench.forEach((b, idx) => {
        if (!trOnly || b.owner === "Team Rocket") valid.add(`bench:${idx}`);
      });
      if (!valid.size) {
        return { allowed: false, reason: "이 에너지를 붙일 수 있는 대상 포켓몬이 없습니다." };
      }
      return { allowed: true, kind: "attach_energy", validSlots: valid };
    }

    // 5. Trainer — Tool -> Any own Pokémon without a tool
    if (card.category === "trainer" && card.subtype === "tool") {
      const valid = new Set();
      if (state.me.active && !state.me.active.attached_tool) valid.add("active");
      state.me.bench.forEach((b, idx) => {
        if (!b.attached_tool) valid.add(`bench:${idx}`);
      });
      if (!valid.size) {
        return { allowed: false, reason: "도구를 장착할 수 있는 빈 포켓몬이 없습니다 (포켓몬당 1개)." };
      }
      return { allowed: true, kind: "attach_tool", validSlots: valid };
    }

    // 6. Trainer — Stadium -> Stadium Zone or Playmat Field
    if (card.category === "trainer" && card.subtype === "stadium") {
      if (state.turn_flags.stadium_played) {
        return { allowed: false, reason: "스타디움은 한 차례에 1장만 내놓을 수 있습니다." };
      }
      return { allowed: true, kind: "stadium", validSlots: new Set(["stadium", "field"]) };
    }

    // 7. Trainer — Fossil Item -> Bench or Field
    if (card.category === "trainer" && card.is_fossil) {
      const maxB = state.me.max_bench || 5;
      if (state.me.bench.length >= maxB) {
        return { allowed: false, reason: `벤치가 가득 찼습니다 (최대 ${maxB}마리).` };
      }
      return { allowed: true, kind: "trainer_field", validSlots: new Set(["bench", "field"]) };
    }

    // 8. Trainer — Supporter / Item -> Center Battlefield Field
    if (card.category === "trainer") {
      const isCarmine = card.en_name === "Carmine" || (card.en_text || "").includes("during your first turn");
      if (card.subtype === "supporter") {
        if (state.turn_number === 1 && !isCarmine) {
          return { allowed: false, reason: "선공 첫 번째 차례에는 서포트를 사용할 수 없습니다 ('시유' 제외)." };
        }
        if (state.turn_flags.supporter_played) {
          return { allowed: false, reason: "서포트는 한 차례에 1장만 사용할 수 있습니다." };
        }
      }
      return { allowed: true, kind: "trainer_field", validSlots: new Set(["field"]) };
    }

    return { allowed: false, reason: "" };
  }

  _beginDragVisual(clientX, clientY) {
    const d = this.drag;
    d.active = true;
    d.dropPlan = this._computeDropPlan(d.card);
    if (d.sourceEl) d.sourceEl.classList.add("dragging-source");

    // Create floating ghost card
    const ghost = document.createElement("div");
    ghost.className = "drag-ghost-card";
    ghost.innerHTML = renderScanCardTileHTML(d.card, "", true, true);
    ghost.style.left = `${clientX}px`;
    ghost.style.top = `${clientY}px`;
    document.body.appendChild(ghost);
    d.ghostEl = ghost;
    document.body.classList.add("is-dragging-card");

    // Highlight valid drop zones on the playmat!
    if (d.dropPlan.allowed) {
      const kind = d.dropPlan.kind;
      if (kind === "setup_basic") {
        document.getElementById("my-active-slot").classList.add("drop-valid");
        document.getElementById("my-bench-row").classList.add("drop-valid");
      } else if (kind === "basic_bench") {
        document.getElementById("my-bench-row").classList.add("drop-valid");
      } else if (kind === "stadium") {
        document.getElementById("stadium-slot").classList.add("drop-valid");
        this._showFieldDropHint(`🏟️ 스타디움 존 또는 필드에 놓아 [${d.card.name}] 발동!`);
      } else if (kind === "trainer_field") {
        document.getElementById("trainer-play-dropzone").classList.add("drop-valid-field");
        this._showFieldDropHint(`✨ 필드에 놓아 [${d.card.name}] 사용!`);
      } else if (kind === "attach_energy" || kind === "attach_tool" || kind === "evolve") {
        if (d.dropPlan.benchAlso) document.getElementById("my-bench-row").classList.add("drop-valid");
        d.dropPlan.validSlots.forEach((slotKey) => {
          const el = document.querySelector(`[data-own-slot="${slotKey}"]`);
          if (el) el.classList.add("drop-valid");
        });
      }
    }
  }

  _showFieldDropHint(text) {
    const el = document.getElementById("trainer-drop-hint");
    if (!el) return;
    el.textContent = text;
    el.classList.remove("hidden");
  }

  _clearAllHoverClasses() {
    document.querySelectorAll(".drop-hover").forEach((el) => el.classList.remove("drop-hover"));
  }

  _updateDragHover(clientX, clientY) {
    this._clearAllHoverClasses();
    const d = this.drag;
    if (!d || !d.dropPlan?.allowed) return;
    const targetEl = this._findDropTargetEl(d.dropPlan, clientX, clientY);
    if (targetEl) targetEl.classList.add("drop-hover");
  }

  _findDropTargetEl(plan, clientX, clientY) {
    const els = document.elementsFromPoint(clientX, clientY);
    const kind = plan.kind;

    if (kind === "setup_basic") {
      const act = els.find((el) => el.id === "my-active-slot");
      if (act) return act;
      if (plan.activeOnly) return null;
      const bench = els.find((el) => el.id === "my-bench-row");
      if (bench) return bench;
      return null;
    }

    if (kind === "basic_bench") {
      return els.find((el) => el.id === "my-bench-row") || null;
    }

    if (kind === "attach_energy" || kind === "attach_tool" || kind === "evolve") {
      for (const el of els) {
        const slotNode = el.closest?.("[data-own-slot]");
        if (slotNode && plan.validSlots.has(slotNode.dataset.ownSlot)) {
          return slotNode;
        }
      }
      if (plan.benchAlso) return els.find((el) => el.id === "my-bench-row") || null;
      return null;
    }

    if (kind === "stadium") {
      const st = els.find((el) => el.id === "stadium-slot");
      if (st) return st;
      return els.find((el) => el.id === "trainer-play-dropzone") || null;
    }

    if (kind === "trainer_field") {
      return els.find((el) => el.id === "trainer-play-dropzone") || null;
    }

    return null;
  }

  _completeDrop(d, clientX, clientY) {
    const plan = d.dropPlan;
    // If released back inside the hand tray, silently cancel drag
    const els = document.elementsFromPoint(clientX, clientY);
    if (els.some((el) => el.id === "my-hand-tray")) return;

    if (!plan || !plan.allowed) {
      if (plan?.reason) this.showToast(plan.reason, "warn");
      return;
    }

    const hit = this._findDropTargetEl(plan, clientX, clientY);
    if (!hit) {
      // Dropped outside valid target zone -> gentle hint
      this._showDragHintForCard(d.card);
      return;
    }

    if (plan.kind === "setup_basic") {
      sfx.cardPlay();
      if (hit.id === "my-active-slot") {
        this.sendAction({ type: "setup_active", hand_uid: d.handUid });
      } else {
        if (!this.state.me.active) {
          this.sendAction({ type: "setup_active", hand_uid: d.handUid });
        } else {
          this.sendAction({ type: "setup_bench", hand_uid: d.handUid });
        }
      }
    } else if (plan.kind === "basic_bench") {
      sfx.cardPlay();
      this.sendAction({ type: "play_basic_bench", hand_uid: d.handUid });
    } else if (plan.kind === "attach_energy") {
      sfx.energy();
      this.sendAction({ type: "attach_energy", hand_uid: d.handUid, target: hit.dataset.ownSlot });
    } else if (plan.kind === "attach_tool") {
      sfx.cardPlay();
      this.sendAction({ type: "attach_tool", hand_uid: d.handUid, target: hit.dataset.ownSlot });
    } else if (plan.kind === "evolve" && hit.id === "my-bench-row") {
      sfx.cardPlay();
      this.sendAction({ type: "play_basic_bench", hand_uid: d.handUid });
    } else if (plan.kind === "evolve") {
      sfx.evolve();
      this.sendAction({ type: "evolve", hand_uid: d.handUid, target: hit.dataset.ownSlot });
    } else if (plan.kind === "stadium") {
      sfx.cardPlay();
      this.sendAction({ type: "play_stadium", hand_uid: d.handUid });
    } else if (plan.kind === "trainer_field") {
      sfx.cardPlay();
      this.sendAction({ type: "play_trainer", hand_uid: d.handUid });
    }
  }

  _cleanupDragVisual(d) {
    if (d.ghostEl) d.ghostEl.remove();
    if (d.sourceEl) d.sourceEl.classList.remove("dragging-source");
    document.body.classList.remove("is-dragging-card");
    document.querySelectorAll(".drop-valid, .drop-valid-field, .drop-hover").forEach((el) => {
      el.classList.remove("drop-valid", "drop-valid-field", "drop-hover");
    });
    document.getElementById("trainer-drop-hint")?.classList.add("hidden");
  }

  _showDragHintForCard(card) {
    if (this.state?.phase === "setup") {
      this.showToast("🖐️ 기본 포켓몬을 드래그해서 [내 배틀필드] 또는 [내 벤치]에 놓아주세요!", "info");
      return;
    }
    if (card.category === "pokemon" && card.stage === "basic") {
      this.showToast(`🖐️ [${card.name}]을(를) 드래그해서 [내 벤치] 자리에 내려놓으세요!`, "info");
    } else if (card.category === "pokemon") {
      this.showToast(`🖐️ [${card.name}]을(를) 진화시킬 [${card.evolves_from_name}] 위로 드래그하세요!`, "info");
    } else if (card.category === "energy") {
      this.showToast(`🖐️ [${card.name}]을(를) 장착할 내 포켓몬 위로 드래그하세요!`, "info");
    } else if (card.category === "trainer" && card.subtype === "tool") {
      this.showToast(`🖐️ 도구 [${card.name}]을(를) 장착할 내 포켓몬 위로 드래그하세요!`, "info");
    } else if (card.category === "trainer" && card.subtype === "stadium") {
      this.showToast(`🖐️ 스타디움 [${card.name}]을(를) 우측 [스타디움 존]이나 필드로 드래그하세요!`, "info");
    } else if (card.category === "trainer") {
      this.showToast(`🖐️ [${card.name}]을(를) 중앙 필드 위로 드래그해서 사용하세요!`, "info");
    }
  }

  clearTargeting(rerender = true) {
    this.targeting = null;
    document.getElementById("targeting-banner").classList.add("hidden");
    if (rerender && this.state) this.render(this.state, true);
  }

  _setTargeting(mode, text, validTargets, extra = {}) {
    this.targeting = { mode, validTargets: new Set(validTargets), ...extra };
    document.getElementById("targeting-text").textContent = text;
    document.getElementById("targeting-banner").classList.remove("hidden");
    this.render(this.state, true);
  }

  showEmoteBubble(senderName, text) {
    const anchor = document.getElementById("emote-bubble-anchor");
    const div = document.createElement("div");
    div.className = "emote-toast-bubble";
    div.textContent = `${senderName}: ${text}`;
    anchor.innerHTML = "";
    anchor.appendChild(div);
    sfx.click();
  }

  openPileViewer(title, cardsList) {
    const modal = document.getElementById("modal-pile-viewer");
    document.getElementById("pile-viewer-title").textContent = `${title} (${cardsList.length}장)`;
    const grid = document.getElementById("pile-viewer-grid");

    if (!cardsList.length) {
      grid.innerHTML = `<div style="grid-column:1/-1;text-align:center;color:var(--text-muted);padding:24px;">트래쉬된 카드가 없습니다.</div>`;
    } else {
      grid.innerHTML = cardsList
        .slice()
        .reverse()
        .map((inst) => {
          const c = this.cards[inst.card_id];
          return `<div data-card-id="${escapeHtml(c.id)}">${renderScanCardTileHTML(c, "", false, true)}</div>`;
        })
        .join("");
      grid.onclick = (e) => {
        const el = e.target.closest("[data-card-id]");
        if (el) openCardDetailModal(this.cards[el.dataset.cardId]);
      };
    }
    modal.classList.remove("hidden");
  }

  // =========================================================================
  // FLICKER-FREE KEYED DOM PATCHERS
  // =========================================================================
  _patchDiscardZone(zoneId, countId, discardList) {
    const el = document.getElementById(zoneId);
    const cntEl = document.getElementById(countId);
    const list = discardList || [];
    const total = list.length;
    if (cntEl) cntEl.textContent = String(total);
    if (!el) return;

    if (total === 0) {
      el.classList.remove("has-cards");
      if (el.dataset.topCid !== "") {
        el.dataset.topCid = "";
        el.dataset.topImg = "";
        el.innerHTML = `<div class="discard-empty-text">🗑️<br/>트래쉬<br/>(0장)</div>`;
      }
      return;
    }

    const topInst = list[total - 1];
    const topCard = this.cards[topInst.card_id];
    if (!topCard) return;
    const imgSrc = getCardImageUrl(topCard, false);
    el.classList.add("has-cards");

    if (el.dataset.topCid === topCard.id && el.dataset.topImg === imgSrc) {
      const badge = el.querySelector(".discard-count-badge");
      if (badge && badge.textContent !== `${total}장`) badge.textContent = `${total}장`;
      return;
    }

    el.dataset.topCid = topCard.id;
    el.dataset.topImg = imgSrc;
    el.innerHTML = `
      <div class="discard-pile-card">
        ${renderCardImageTag(topCard, "", true)}
        <span class="discard-count-badge">${total}장</span>
      </div>
    `;
  }

  _patchPrizeSlots(containerId, countId, prizeSlots) {
    const el = document.getElementById(containerId);
    const slots = prizeSlots || [true, true, true, true, true, true];
    const remaining = slots.filter(Boolean).length;
    const numEl = document.getElementById(countId);
    if (numEl) numEl.textContent = String(remaining);

    // Initialize 6 persistent physical card-back slots once (never recreate <img>!)
    if (el.children.length !== 6) {
      el.innerHTML = Array.from({ length: 6 }, (_, idx) => {
        return `
          <div class="prize-card-slot" data-prize-idx="${idx}" title="프라이즈 #${idx + 1}">
            <img src="${CARD_BACK_SRC}" alt="프라이즈 카드 뒷면" class="prize-card-back-img" draggable="false" />
            <span class="prize-slot-num">${idx + 1}</span>
          </div>
        `;
      }).join("");
    }

    for (let i = 0; i < 6; i++) {
      const node = el.children[i];
      const present = Boolean(slots[i]);
      node.classList.toggle("taken", !present);
      node.title = `프라이즈 #${i + 1} (${present ? "세트됨" : "획득 완료"})`;
    }
  }

  _patchStadiumSlot(state) {
    const el = document.getElementById("stadium-slot");
    if (!state.stadium) {
      if (el.dataset.stadiumCid !== "") {
        el.dataset.stadiumCid = "";
        el.dataset.stadiumImg = "";
        el.innerHTML = `<div style="font-size:0.7rem;color:var(--text-muted);padding:8px;">펼쳐진 스타디움 없음</div>`;
      }
      return;
    }

    const c = this.cards[state.stadium.card_id];
    if (!c) return;
    const imgSrc = getCardImageUrl(c, false);
    const enText = (c.en_text || "").toLowerCase();
    const isActivatable =
      enText.includes("once during each player's turn") || c.en_name === "Grand Tree" || c.en_name === "Levincia";
    const canUse = state.is_my_turn && isActivatable && !state.stadium.used_by_me;

    const actionHTML = canUse
      ? `<button class="bp-ability-btn" data-use-stadium="1">🏟️ 효과 발동</button>`
      : `<div style="font-size:0.6rem;color:#38bdf8;text-align:center;">상시 적용 중</div>`;

    if (el.dataset.stadiumCid === c.id && el.dataset.stadiumImg === imgSrc) {
      const actionBox = el.querySelector(".stadium-action-box");
      if (actionBox && actionBox.innerHTML !== actionHTML) {
        actionBox.innerHTML = actionHTML;
      }
      return;
    }

    el.dataset.stadiumCid = c.id;
    el.dataset.stadiumImg = imgSrc;
    el.innerHTML = `
      <div class="stadium-card-full" data-card-id="${escapeHtml(c.id)}" title="클릭하여 스타디움 상세 보기">
        ${renderCardImageTag(c, "", true)}
        <div class="bp-overlay-bottom">
          <div style="font-size:0.68rem;font-weight:800;text-align:center;text-shadow:0 1px 4px #000;">${escapeHtml(c.name)}</div>
          <div class="stadium-action-box">${actionHTML}</div>
        </div>
      </div>
    `;
  }

  _buildBoardPokemonParts(slot, slotKey, isOwn, state) {
    const cdef = this.cards[slot.card_id];
    const hpPct = Math.max(0, Math.min(100, (slot.current_hp / slot.max_hp) * 100));
    const hpColorClass = hpPct <= 28 ? "crit" : hpPct <= 55 ? "warn" : "";
    const isTargetable = isOwn && this.targeting && this.targeting.validTargets.has(slotKey);

    let rotClass = "";
    if (slot.statuses.includes("asleep")) rotClass = "rot-asleep";
    else if (slot.statuses.includes("paralyzed")) rotClass = "rot-paralyzed";
    else if (slot.statuses.includes("confused")) rotClass = "rot-confused";

    const energiesHTML = (slot.attached_energies || [])
      .map((e) => {
        const prov = effectiveEnergyProvidesClient(slot, e, this.cards);
        const edef = this.cards[e.card_id];
        return prov
          .map((p) => `<span class="energy-orb" title="${escapeHtml(edef?.name)}">${TYPE_ICONS[p] || "⭐"}</span>`)
          .join("");
      })
      .join("");

    let toolBadgeHTML = "";
    if (slot.attached_tool) {
      const tdef = this.cards[slot.attached_tool.card_id];
      toolBadgeHTML = `<span class="tool-mini-badge ${slot.tool_disabled ? "disabled" : ""}" data-tool-cid="${escapeHtml(
        slot.attached_tool.card_id
      )}" title="${escapeHtml(tdef?.name)} ${slot.tool_disabled ? "(재밍타워로 무효화됨)" : ""}">🛡️${escapeHtml(
        tdef?.name || "도구"
      )}</span>`;
    }

    const statusesHTML = (slot.statuses || [])
      .map((s) => `<span class="status-pill status-${s}">${STATUS_KO[s] || s}</span>`)
      .join("");

    let abilityBtns = "";
    if (isOwn && state.is_my_turn && !this.targeting) {
      (cdef.abilities || []).forEach((ab, abIdx) => {
        const low = (ab.en_text || "").toLowerCase();
        const isPassive =
          low.includes("when you play this pokémon from your hand") ||
          (!low.includes("once during your turn") &&
            !low.includes("as often as you like") &&
            !["Recon Directive", "Teal Dance", "Flip the Script", "Fan Call", "Cursed Blast", "Adrena-Brain", "Trade", "Solar Transfer"].includes(
              ab.en_name
            ));
        if (!isPassive && (!slot.ability_used || low.includes("as often as you like"))) {
          abilityBtns += `<button class="bp-ability-btn" data-use-ability="${slotKey}|${abIdx}" title="${escapeHtml(
            ab.text || ab.en_text
          )}">✨ ${escapeHtml(ab.name)}</button>`;
        }
      });

      if (slot.is_fossil_body) {
        abilityBtns += `<button class="bp-ability-btn" data-discard-fossil="${slotKey}">🦴 화석 트래쉬</button>`;
      }
    }

    const bottomHTML =
      energiesHTML || toolBadgeHTML || abilityBtns
        ? `${energiesHTML || toolBadgeHTML ? `<div class="bp-meta-row"><div class="bp-energies">${energiesHTML}</div>${toolBadgeHTML}</div>` : ""}${abilityBtns}`
        : "";

    const classes = [
      "board-pkm",
      `type-${slot.type}`,
      slot.is_ex ? "is-ex" : "",
      slot.is_mega ? "is-mega" : "",
      slot.is_tera ? "is-tera" : "",
      isTargetable ? "targetable-slot" : "",
      rotClass,
    ]
      .filter(Boolean)
      .join(" ");

    return { cdef, hpPct, hpColorClass, classes, statusesHTML, bottomHTML };
  }

  _patchBoardSlot(containerEl, slot, slotKey, isOwn, state, emptyHTML) {
    if (!slot) {
      const existingPkm = containerEl.querySelector(":scope > .board-pkm");
      if (existingPkm || containerEl.dataset.emptySig !== emptyHTML) {
        containerEl.dataset.emptySig = emptyHTML;
        containerEl.innerHTML = emptyHTML;
      }
      return;
    }

    containerEl.dataset.emptySig = "";
    const parts = this._buildBoardPokemonParts(slot, slotKey, isOwn, state);
    const imgSrc = getCardImageUrl(parts.cdef, false);
    const existing = containerEl.querySelector(":scope > .board-pkm");

    if (
      existing &&
      existing.dataset.cardId === slot.card_id &&
      existing.dataset.imgSrc === imgSrc &&
      (isOwn ? existing.dataset.ownSlot === slotKey : !existing.dataset.ownSlot)
    ) {
      // IN-PLACE UPDATE: Never touch .bp-card-face or its <img> -> ZERO FLICKER!
      const keepDropValid = existing.classList.contains("drop-valid");
      const keepDropHover = existing.classList.contains("drop-hover");
      existing.className = `${parts.classes}${keepDropValid ? " drop-valid" : ""}${keepDropHover ? " drop-hover" : ""}`;
      existing.title = `${slot.name} (${slot.current_hp}/${slot.max_hp} HP) — 클릭/우클릭으로 크게 보기`;

      const nameEl = existing.querySelector(".bp-name");
      if (nameEl && nameEl.textContent !== slot.name) nameEl.textContent = slot.name;

      const hpNumEl = existing.querySelector(".bp-hp-num");
      const hpStr = `${slot.current_hp}/${slot.max_hp}`;
      if (hpNumEl && hpNumEl.textContent !== hpStr) hpNumEl.textContent = hpStr;

      const fillEl = existing.querySelector(".bp-hp-fill");
      if (fillEl) {
        fillEl.className = `bp-hp-fill ${parts.hpColorClass}`;
        fillEl.style.width = `${parts.hpPct}%`;
      }

      const dmgEl = existing.querySelector(".bp-dmg-counter");
      if (dmgEl) {
        if (slot.damage > 0) {
          dmgEl.textContent = `-${slot.damage}`;
          dmgEl.classList.remove("hidden");
        } else {
          dmgEl.classList.add("hidden");
        }
      }

      const stEl = existing.querySelector(".bp-statuses");
      if (stEl && stEl.dataset.sig !== parts.statusesHTML) {
        stEl.dataset.sig = parts.statusesHTML;
        stEl.innerHTML = parts.statusesHTML;
        stEl.classList.toggle("hidden", !parts.statusesHTML);
      }

      const botEl = existing.querySelector(".bp-overlay-bottom");
      if (botEl && botEl.dataset.sig !== parts.bottomHTML) {
        botEl.dataset.sig = parts.bottomHTML;
        botEl.innerHTML = parts.bottomHTML;
        botEl.classList.toggle("hidden", !parts.bottomHTML);
      }
      return;
    }

    // Create fresh .board-pkm node only when card_id or language image URL actually changed
    containerEl.innerHTML = `
      <div class="${parts.classes}"
           ${isOwn ? `data-own-slot="${slotKey}"` : ""}
           data-card-id="${escapeHtml(slot.card_id)}"
           data-img-src="${escapeHtml(imgSrc)}"
           title="${escapeHtml(slot.name)} (${slot.current_hp}/${slot.max_hp} HP) — 클릭/우클릭으로 크게 보기">
        <div class="bp-card-face">
          ${renderCardImageTag(parts.cdef, "", true)}
        </div>
        <div class="bp-overlay-top">
          <div class="bp-top">
            <span class="bp-name">${escapeHtml(slot.name)}</span>
            <span class="bp-hp-num">${slot.current_hp}/${slot.max_hp}</span>
          </div>
          <div class="bp-hp-bar">
            <div class="bp-hp-fill ${parts.hpColorClass}" style="width:${parts.hpPct}%"></div>
          </div>
        </div>
        <span class="bp-dmg-counter ${slot.damage > 0 ? "" : "hidden"}">-${slot.damage}</span>
        <div class="bp-statuses ${parts.statusesHTML ? "" : "hidden"}" data-sig="${escapeHtml(parts.statusesHTML)}">${parts.statusesHTML}</div>
        <div class="bp-overlay-bottom ${parts.bottomHTML ? "" : "hidden"}" data-sig="${escapeHtml(parts.bottomHTML)}">${parts.bottomHTML}</div>
      </div>
    `;
  }

  _patchBenchRow(rowEl, benchList, maxB, isOwn, state, hiddenSetupCount = 0) {
    rowEl.classList.toggle("bench-8", maxB === 8);

    // Ensure exact number of persistent wrapper cells (5 or 8)
    while (rowEl.children.length < maxB) {
      const cell = document.createElement("div");
      cell.className = "bench-cell";
      rowEl.appendChild(cell);
    }
    while (rowEl.children.length > maxB) {
      rowEl.lastElementChild.remove();
    }

    for (let i = 0; i < maxB; i++) {
      const cell = rowEl.children[i];
      if (!isOwn && state.phase === "setup" && i < hiddenSetupCount) {
        const backHTML = `<div class="bench-card-back"><img src="${CARD_BACK_SRC}" alt="뒷면 세트" draggable="false" /></div>`;
        this._patchBoardSlot(cell, null, `bench:${i}`, false, state, backHTML);
      } else {
        const slot = benchList[i] || null;
        const emptyHTML = `<div class="bench-slot-empty">${isOwn ? `내 벤치 ${i + 1}` : `상대 벤치 ${i + 1}`}</div>`;
        this._patchBoardSlot(cell, slot, `bench:${i}`, isOwn, state, emptyHTML);
      }
    }
  }

  _patchHandTray(handTray, handList, state) {
    // Reuse existing .hand-card-wrap nodes by uid + imgSrc so hand cards NEVER flicker on AI actions!
    const existingByUid = new Map();
    Array.from(handTray.children).forEach((node) => {
      if (node.dataset?.handUid) existingByUid.set(node.dataset.handUid, node);
    });

    const desiredNodes = [];
    for (const inst of handList) {
      const c = this.cards[inst.card_id];
      if (!c) continue;
      const imgSrc = getCardImageUrl(c, false);
      const isSelected = this.targeting && this.targeting.hand_uid === inst.uid;
      const playable = this._isHandCardPlayableHint(c, state);

      let node = existingByUid.get(inst.uid);
      if (node && node.dataset.cardId === c.id && node.dataset.imgSrc === imgSrc) {
        node.classList.toggle("playable", playable);
        node.classList.toggle("selected-hand", Boolean(isSelected));
        existingByUid.delete(inst.uid);
      } else {
        const tmp = document.createElement("div");
        tmp.innerHTML = `
          <div class="hand-card-wrap ${playable ? "playable" : ""} ${isSelected ? "selected-hand" : ""}"
               data-hand-uid="${escapeHtml(inst.uid)}"
               data-card-id="${escapeHtml(c.id)}"
               data-img-src="${escapeHtml(imgSrc)}">
            ${renderScanCardTileHTML(c, "", true, true)}
            <button class="hand-zoom-btn" data-zoom-card="${escapeHtml(c.id)}" title="고화질 카드 상세 보기">🔍</button>
          </div>
        `;
        node = tmp.firstElementChild;
      }
      desiredNodes.push(node);
    }

    // Remove played/discarded hand cards
    existingByUid.forEach((oldNode) => oldNode.remove());

    // Reorder / append only nodes that moved or are new
    desiredNodes.forEach((node, idx) => {
      const currentAtIdx = handTray.children[idx];
      if (currentAtIdx !== node) {
        handTray.insertBefore(node, currentAtIdx || null);
      }
    });
  }

  // =========================================================================
  // MAIN RENDER LOOP
  // =========================================================================
  render(state, skipEventEffects = false) {
    const prevState = this.state;
    this.state = state;

    if (!prevState || prevState.turn_number !== state.turn_number || prevState.phase !== state.phase) {
      this.targeting = null;
      document.getElementById("targeting-banner").classList.add("hidden");
    }

    if (state.phase === "main") {
      const turnChanged =
        !prevState ||
        prevState.phase !== "main" ||
        prevState.turn_number !== state.turn_number ||
        prevState.active_player !== state.active_player;
      if (turnChanged) {
        this._showTurnSplash(state.active_player === state.viewer_pid, state.turn_number);
      }
    }

    // 1. HUDs & Side Physical 6-Card Real-Back Prize Zones
    document.getElementById("opp-name").textContent = state.opponent.name;
    document.getElementById("opp-conn-badge").textContent = state.opponent.is_ai
      ? "H·I·J 전술 AI"
      : state.opponent_connected
      ? state.phase === "setup" && state.opponent.setup_ready
        ? "세트 완료"
        : "접속 중"
      : "연결 끊김";

    document.getElementById("opp-hand-count").textContent = state.opponent.hand_count;
    document.getElementById("opp-deck-count").textContent = state.opponent.deck_count;
    document.getElementById("opp-discard-count").textContent = state.opponent.discard.length;
    this._patchPrizeSlots("opp-prizes-slots", "opp-prize-num", state.opponent.prize_slots);
    this._patchDiscardZone("opp-discard-zone", "opp-discard-zone-count", state.opponent.discard);

    const oppFan = document.getElementById("opp-hand-fan");
    const fanCount = Math.min(10, state.opponent.hand_count);
    if (oppFan.children.length !== fanCount) {
      oppFan.innerHTML = Array.from(
        { length: fanCount },
        () => `<img src="${CARD_BACK_SRC}" alt="상대 패" class="card-back-tiny-img" draggable="false" />`
      ).join("");
    }

    document.getElementById("my-name").textContent = state.me.name;
    document.getElementById("my-hand-count").textContent = state.me.hand.length;
    document.getElementById("my-deck-count").textContent = state.me.deck_count;
    document.getElementById("my-discard-count").textContent = state.me.discard.length;
    this._patchPrizeSlots("my-prizes-slots", "my-prize-num", state.me.prize_slots);
    this._patchDiscardZone("my-discard-zone", "my-discard-zone-count", state.me.discard);

    // 2. Stadium & Turn Banner
    this._patchStadiumSlot(state);

    const turnBanner = document.getElementById("turn-banner");
    const turnSub = document.getElementById("turn-subinfo");
    const flagsBar = document.getElementById("turn-flags-bar");

    if (state.phase === "choose_order") {
      turnBanner.className = "turn-banner my-turn";
      turnBanner.textContent = "🪙 선공 / 후공 결정";
      turnSub.textContent = state.waiting_for_opponent_prompt
        ? `${state.opponent.name} 님이 선·후공을 선택 중입니다...`
        : "선공 또는 후공을 선택하세요!";
      flagsBar.innerHTML = "";
    } else if (state.phase === "setup") {
      turnBanner.className = "turn-banner my-turn";
      turnBanner.textContent = "🎴 오프닝 뒷면 세트";
      turnSub.textContent = state.me.setup_ready
        ? "상대의 포켓몬 세트를 기다리는 중..."
        : "패에서 기본 포켓몬을 드래그해 배틀필드·벤치에 놓으세요";
      flagsBar.innerHTML = "";
    } else if (state.phase === "promote") {
      turnBanner.className = "turn-banner";
      turnBanner.textContent = "⚔️ 새 배틀 포켓몬 출전";
      turnSub.textContent = state.waiting_for_opponent_prompt ? "상대 선택 대기 중..." : "벤치 포켓몬을 선택하세요!";
      flagsBar.innerHTML = "";
    } else if (state.phase === "game_over") {
      turnBanner.className = "turn-banner";
      turnBanner.textContent = "🏆 대전 종료";
      turnSub.textContent = state.win_reason;
      flagsBar.innerHTML = "";
    } else {
      const myTurn = state.active_player === state.viewer_pid;
      turnBanner.className = `turn-banner ${myTurn ? "my-turn" : ""}`;
      turnBanner.textContent = myTurn ? `⚡ 내 차례 (턴 ${state.turn_number})` : `⏳ 상대 차례 (턴 ${state.turn_number})`;
      turnSub.textContent =
        state.turn_number === 1
          ? "선공 1턴: 공격 불가 · 일반 서포트 불가(시유 가능)"
          : state.waiting_for_opponent_prompt
          ? "상대방이 효과를 선택 중입니다..."
          : myTurn
          ? "패에서 카드를 드래그해 배치·장착·사용하세요"
          : `${state.opponent.name} 행동 중`;

      const f = state.turn_flags;
      flagsBar.innerHTML = `
        <span class="flag-chip ${f.energy_attached ? "used" : ""}">⚡에너지</span>
        <span class="flag-chip ${f.supporter_played ? "used" : ""}">🎓서포트</span>
        <span class="flag-chip ${f.stadium_played ? "used" : ""}">🏟️스타디움</span>
        <span class="flag-chip ${f.retreated ? "used" : ""}">🏃후퇴</span>
        ${f.briar_active ? `<span class="flag-chip boost">💎브라이어+1프라이즈</span>` : ""}
        ${f.pluspower_bonus + f.ex_damage_boost > 0 ? `<span class="flag-chip boost">💥추가타점</span>` : ""}
      `;
    }

    // 3. Flicker-Free Board Reconciliation (Opponent Bench & Active, My Active & Bench)
    const oppMaxB = state.opponent.max_bench || 5;
    this._patchBenchRow(
      document.getElementById("opp-bench-row"),
      state.opponent.bench,
      oppMaxB,
      false,
      state,
      state.opponent.opp_bench_setup_count || 0
    );

    const oppActiveEl = document.getElementById("opp-active-slot");
    if (state.phase === "setup" || state.phase === "choose_order") {
      const oppSetupHTML = state.opponent.setup_ready
        ? `<div class="bench-card-back"><img src="${CARD_BACK_SRC}" alt="상대 뒷면 세트" draggable="false" /></div>`
        : `<div style="font-size:0.72rem;color:var(--text-muted);text-align:center;padding:8px;">상대 대기 중...</div>`;
      this._patchBoardSlot(oppActiveEl, null, "active", false, state, oppSetupHTML);
    } else {
      this._patchBoardSlot(
        oppActiveEl,
        state.opponent.active,
        "active",
        false,
        state,
        `<span style="font-size:0.74rem;color:var(--text-muted);">비어 있음</span>`
      );
    }

    const myActiveEl = document.getElementById("my-active-slot");
    const myEmptyActiveHTML = `<span style="font-size:0.72rem;color:var(--accent-gold);text-align:center;padding:8px;">${
      state.phase === "setup" ? "기본 포켓몬을\n여기로 드래그!" : "비어 있음"
    }</span>`;
    this._patchBoardSlot(myActiveEl, state.me.active, "active", true, state, myEmptyActiveHTML);

    const myMaxB = state.me.max_bench || 5;
    this._patchBenchRow(document.getElementById("my-bench-row"), state.me.bench, myMaxB, true, state, 0);

    // 4. Command Panel & Flicker-Free Hand Tray
    this._renderCommands(state);
    this._patchHandTray(document.getElementById("my-hand-tray"), state.me.hand, state);

    // 5. Logs (only update DOM when last log seq changed!)
    const logs = state.logs || [];
    const logSig = logs.length ? `${logs.length}:${logs[logs.length - 1].seq}` : "0";
    if (logSig !== this._lastLogSig) {
      this._lastLogSig = logSig;
      const logEl = document.getElementById("battle-log-list");
      logEl.innerHTML = logs
        .map((l) => `<div class="log-item kind-${escapeHtml(l.kind)}">${escapeHtml(l.text)}</div>`)
        .join("");
      logEl.scrollTop = logEl.scrollHeight;
    }

    // 6. Prompts & Effects
    this._renderPromptModal(state.pending_prompt);

    if (!skipEventEffects && state.last_event && state.last_event.seq > this.lastEventSeq) {
      this.lastEventSeq = state.last_event.seq;
      this._playLastEventEffect(state.last_event, state);
    }

    if (state.phase === "game_over") {
      const goModal = document.getElementById("modal-game-over");
      if (goModal.classList.contains("hidden")) {
        const won = state.winner === state.viewer_pid;
        const badge = document.getElementById("gameover-badge");
        badge.textContent = won ? "🏆 VICTORY" : "DEFEAT";
        badge.className = `gameover-badge ${won ? "" : "lose"}`;
        document.getElementById("gameover-title").textContent = won ? "대전에서 승리했습니다!" : "아쉽게 패배했습니다";
        document.getElementById("gameover-reason").textContent = state.win_reason;
        goModal.classList.remove("hidden");
        if (won) sfx.victory();
        else sfx.defeat();
      }
    } else {
      document.getElementById("modal-game-over").classList.add("hidden");
    }
  }

  _isHandCardPlayableHint(card, state) {
    if (state.phase === "setup" && !state.me.setup_ready) {
      return card.category === "pokemon" && (card.stage === "basic" || (card.abilities || []).some((a) => a.en_name === "Explosiveness"));
    }
    if (!state.is_my_turn) return false;
    if (card.category === "energy") return !state.turn_flags.energy_attached;
    if (card.category === "pokemon" && card.stage === "basic") {
      return state.me.bench.length < (state.me.max_bench || 5);
    }
    if (card.category === "pokemon" && (card.stage === "stage1" || card.stage === "stage2")) {
      if (state.turn_number <= 2) return false;
      const forestActive = Boolean(
        state.stadium &&
          (state.stadium.en_name === "Forest of Vitality" ||
            this.cards[state.stadium.card_id]?.en_name === "Forest of Vitality")
      );
      const allOwn = [...(state.me.active ? [state.me.active] : []), ...state.me.bench];
      return allOwn.some(
        (s) =>
          s.en_name === card.evolves_from &&
          (s.entered_turn < state.turn_number || (forestActive && s.type === "Grass" && card.type === "Grass"))
      );
    }
    if (card.category === "trainer") {
      if (card.subtype === "stadium") return !state.turn_flags.stadium_played;
      if (card.subtype === "tool") {
        const allOwn = [...(state.me.active ? [state.me.active] : []), ...state.me.bench];
        return allOwn.some((s) => !s.attached_tool);
      }
      if (card.subtype === "supporter") {
        const isCarmine = card.en_name === "Carmine" || (card.en_text || "").includes("during your first turn");
        return (state.turn_number > 1 || isCarmine) && !state.turn_flags.supporter_played;
      }
      return true;
    }
    return false;
  }

  _renderCommands(state) {
    const cmdBar = document.getElementById("battle-command-bar");
    const panelBody = document.getElementById("command-panel-body");

    if (state.phase === "choose_order") {
      cmdBar.innerHTML = `<span class="valid-badge invalid">🪙 선·후공 결정 중</span>`;
      panelBody.innerHTML = `<div style="font-size:0.8rem;color:var(--text-muted);">동전 던지기 승자가 선공 또는 후공을 선택합니다.</div>`;
      return;
    }

    if (state.phase === "setup") {
      const canReady = Boolean(state.me.active) && !state.me.setup_ready;
      cmdBar.innerHTML = state.me.setup_ready
        ? `<span class="valid-badge valid">✅ 세트 완료 (상대 대기)</span>`
        : `<button class="btn btn-gold btn-sm" id="btn-setup-ready-hud" ${canReady ? "" : "disabled"}>⚔️ 배틀 준비 완료!</button>`;

      panelBody.innerHTML = `
        <p style="font-size:0.79rem;color:var(--text-muted);line-height:1.45;">
          패에서 <strong>기본 포켓몬</strong>을 <strong>드래그</strong>하여 내 배틀필드(1마리)와 벤치(최대 5마리)에 배치하세요. (배치된 포켓몬을 클릭하면 패로 되돌립니다)
        </p>
        <button class="btn btn-gold btn-block" id="btn-setup-ready-panel" ${canReady ? "" : "disabled"}>
          ${state.me.setup_ready ? "⏳ 상대 대기 중..." : "⚔️ 배틀 준비 완료!"}
        </button>
      `;
      const triggerReady = () => {
        sfx.cardPlay();
        this.sendAction({ type: "setup_ready" });
      };
      document.getElementById("btn-setup-ready-hud")?.addEventListener("click", triggerReady);
      document.getElementById("btn-setup-ready-panel")?.addEventListener("click", triggerReady);
      return;
    }

    const myTurn = state.is_my_turn;
    const active = state.me.active;

    cmdBar.innerHTML = `
      <button class="btn btn-secondary btn-sm" id="btn-retreat-hud" ${
        myTurn && active && !active.is_fossil_body && state.me.bench.length > 0 && !state.turn_flags.retreated ? "" : "disabled"
      }>🏃 후퇴 (${active ? active.retreat_cost : 0})</button>
      <button class="btn btn-gold btn-sm" id="btn-end-turn-hud" ${myTurn ? "" : "disabled"}>⏭️ 턴 종료</button>
    `;

    if (!active) {
      panelBody.innerHTML = `<div style="font-size:0.8rem;color:var(--text-muted);">배틀 포켓몬 출전을 기다리는 중입니다.</div>`;
    } else {
      const immobilized = active.statuses.includes("asleep") || active.statuses.includes("paralyzed");
      const confused = active.statuses.includes("confused");
      const firstTurnNoAtk = state.turn_number === 1;
      const attacks = active.usable_attacks || [];

      const attacksHTML = attacks
        .map((atk, idx) => {
          const hasEnergy = canPayAttackCostClient(active, atk, state, this.cards);
          const recoilLocked = Boolean(active.cant_attack) || (active.blocked_attack && active.blocked_attack === atk.en_name);
          const enabled = myTurn && hasEnergy && !immobilized && !firstTurnNoAtk && !recoilLocked;
          let lockHint = "";
          if (firstTurnNoAtk) lockHint = " [선공 1턴 불가]";
          else if (immobilized) lockHint = " [잠듦/마비]";
          else if (recoilLocked) lockHint = " [지난 턴 반동: 이번 턴 사용 불가]";
          else if (!hasEnergy) lockHint = " [에너지 부족]";
          else if (confused) lockHint = " [😵혼란: 동전 뒷면 시 실패·자해 30]";

          return `
            <button class="attack-cmd-btn" data-atk-idx="${idx}" ${enabled ? "" : "disabled"}>
              <div class="atk-cmd-top">
                <span>${renderCostIcons(atk.cost)} ${escapeHtml(atk.name)}</span>
                <span style="color:#fef08a;">${escapeHtml(atk.damage_raw || (atk.damage > 0 ? atk.damage : "효과"))}</span>
              </div>
              <div class="atk-cmd-desc">${escapeHtml(atk.text || "")}${escapeHtml(lockHint)}</div>
            </button>
          `;
        })
        .join("");

      panelBody.innerHTML = `
        <div style="font-size:0.78rem;font-weight:800;">[${escapeHtml(active.name)}] 기술 선택</div>
        ${attacksHTML || `<div style="font-size:0.76rem;color:var(--text-muted);">사용 가능한 기술이 없습니다.</div>`}
        <button class="btn btn-outline btn-sm btn-block" id="btn-end-turn-panel" ${myTurn ? "" : "disabled"}>
          ⏭️ 공격하지 않고 턴 종료
        </button>
      `;

      panelBody.querySelectorAll("[data-atk-idx]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const idx = parseInt(btn.dataset.atkIdx, 10);
          this.clearTargeting(false);
          this.sendAction({ type: "attack", attack_index: idx });
        });
      });
    }

    document.getElementById("btn-retreat-hud")?.addEventListener("click", () => {
      if (!active || !state.me.bench.length) return;
      const valid = state.me.bench.map((_, idx) => `bench:${idx}`);
      this._setTargeting(
        "retreat",
        `🏃 후퇴(에너지 ${active.retreat_cost}개 트래쉬): 내보낼 벤치 포켓몬을 클릭하세요!`,
        valid
      );
    });

    const endTurnFn = () => {
      this.clearTargeting(false);
      sfx.click();
      this.sendAction({ type: "end_turn" });
    };
    document.getElementById("btn-end-turn-hud")?.addEventListener("click", endTurnFn);
    document.getElementById("btn-end-turn-panel")?.addEventListener("click", endTurnFn);
  }

  _renderPromptModal(prompt) {
    const modal = document.getElementById("modal-prompt");
    if (!prompt) {
      if (!modal.classList.contains("hidden")) {
        modal.classList.add("hidden");
      }
      this._lastPromptSig = "";
      this.discardSelection.clear();
      this.prizeSelection.clear();
      this.fieldEnergySelection.clear();
      return;
    }

    const sig = JSON.stringify({
      t: prompt.type,
      e: prompt.effect,
      title: prompt.title,
      d: Array.from(this.discardSelection),
      p: Array.from(this.prizeSelection),
      fe: Array.from(this.fieldEnergySelection),
      opts: (prompt.options || []).map((o) => `${o.card_id}:${o.count || 1}:${o.value ?? ""}:${o.label ?? ""}`),
      oth: (prompt.deck_other_cards || []).length,
      lang: getCardImageUrl(this.cards[prompt.options?.[0]?.card_id || prompt.targets?.[0]?.card_id], false),
    });
    if (sig === this._lastPromptSig && !modal.classList.contains("hidden")) return;
    this._lastPromptSig = sig;

    const titleEl = document.getElementById("prompt-modal-title");
    const subEl = document.getElementById("prompt-modal-sub");
    const gridEl = document.getElementById("prompt-modal-options");
    const footerEl = document.getElementById("prompt-modal-footer");

    titleEl.textContent = prompt.title || "선택하세요";
    footerEl.innerHTML = "";

    // 1. Pre-game First / Second Turn Order Choice!
    if (prompt.type === "choose_order") {
      subEl.textContent = "오프라인 공식 룰과 동일하게 동전 던지기 승자가 선공/후공을 결정합니다.";
      gridEl.innerHTML = (prompt.options || [])
        .map(
          (o) => `
          <button class="btn ${o.choice === "first" ? "btn-gold" : "btn-primary"} btn-lg"
                  style="grid-column:span 2;padding:18px;"
                  data-order-choice="${escapeHtml(o.choice)}">
            ${escapeHtml(o.label)}
          </button>`
        )
        .join("");
      gridEl.onclick = (e) => {
        const btn = e.target.closest("[data-order-choice]");
        if (!btn) return;
        sfx.cardPlay();
        this.sendAction({ type: "prompt_response", choice: btn.dataset.orderChoice });
      };
    }
    // 2. Mulligan Optional Draw Count Choice!
    else if (prompt.type === "choose_mulligan_draw") {
      subEl.textContent = "상대의 멀리건 횟수만큼 원하는 매수(0~최대치)를 선택해 추가로 뽑을 수 있습니다.";
      gridEl.innerHTML = (prompt.options || [])
        .map(
          (o) => `
          <button class="btn btn-secondary" data-mulligan-cnt="${o.count}">
            ${escapeHtml(o.label)}
          </button>`
        )
        .join("");
      gridEl.onclick = (e) => {
        const btn = e.target.closest("[data-mulligan-cnt]");
        if (!btn) return;
        sfx.cardPlay();
        this.sendAction({ type: "prompt_response", count: parseInt(btn.dataset.mulliganCnt, 10) });
      };
    }
    // 3. Individual 6-Slot Physical Prize Card Selection (with Real Card Back!)
    else if (prompt.type === "choose_prizes") {
      const req = prompt.count || 1;
      const availSet = new Set(prompt.available_slots || []);
      subEl.textContent = `6장의 뒷면 프라이즈 카드 중 가져올 카드 ${req}장을 클릭하세요 (${this.prizeSelection.size}/${req}).`;

      let slotsHTML = "";
      for (let i = 0; i < 6; i++) {
        if (!availSet.has(i)) {
          slotsHTML += `<div style="aspect-ratio:245/342;border:1px dashed var(--border-subtle);border-radius:10px;display:flex;align-items:center;justify-content:center;color:var(--text-muted);font-size:0.78rem;">획득 완료</div>`;
        } else {
          const sel = this.prizeSelection.has(i);
          slotsHTML += `
            <div class="prize-pick-btn ${sel ? "selected" : ""}" data-prize-slot="${i}">
              <img src="${CARD_BACK_SRC}" alt="프라이즈 #${i + 1}" class="prize-pick-back-img" draggable="false" />
              <div class="prize-pick-overlay">
                <div>프라이즈 #${i + 1}</div>
                <small>${sel ? "✅ 선택됨" : "클릭하여 획득"}</small>
              </div>
            </div>
          `;
        }
      }
      gridEl.innerHTML = slotsHTML;
      gridEl.onclick = (e) => {
        const item = e.target.closest("[data-prize-slot]");
        if (!item) return;
        const idx = parseInt(item.dataset.prizeSlot, 10);
        if (req === 1) {
          sfx.cardPlay();
          this.sendAction({ type: "prompt_response", slot_indices: [idx] });
          return;
        }
        if (this.prizeSelection.has(idx)) this.prizeSelection.delete(idx);
        else if (this.prizeSelection.size < req) this.prizeSelection.add(idx);
        sfx.click();
        this._renderPromptModal(prompt);
      };

      footerEl.innerHTML = `
        <button class="btn btn-outline btn-sm" id="btn-auto-prizes">⚡ 순서대로 자동 획득</button>
        ${
          req > 1
            ? `<button class="btn btn-gold" id="btn-confirm-prizes" ${
                this.prizeSelection.size === req ? "" : "disabled"
              }>선택한 ${req}장 가져오기</button>`
            : ""
        }
      `;
      document.getElementById("btn-auto-prizes").onclick = () => {
        this.prizeSelection.clear();
        sfx.cardPlay();
        this.sendAction({ type: "prompt_response", auto: true });
      };
      const confBtn = document.getElementById("btn-confirm-prizes");
      if (confBtn) {
        confBtn.onclick = () => {
          const arr = Array.from(this.prizeSelection);
          this.prizeSelection.clear();
          sfx.cardPlay();
          this.sendAction({ type: "prompt_response", slot_indices: arr });
        };
      }
    }
    // 4. Board Pokemon Target Selection
    else if (["promote_active", "choose_own_pokemon", "choose_opp_bench", "choose_opp_any"].includes(prompt.type)) {
      subEl.textContent = "대상 포켓몬 카드를 클릭하세요.";
      gridEl.innerHTML = (prompt.targets || [])
        .map((t) => {
          const c = this.cards[t.card_id];
          const hpBadge = `<div style="text-align:center;font-size:0.74rem;font-weight:800;color:#fef08a;">HP ${
            t.max_hp - t.damage
          }/${t.max_hp}</div>`;
          return `<div style="cursor:pointer;" data-prompt-target="${escapeHtml(t.target)}">${renderScanCardTileHTML(c, hpBadge, false, true)}</div>`;
        })
        .join("");
      gridEl.onclick = (e) => {
        const item = e.target.closest("[data-prompt-target]");
        if (!item) return;
        sfx.cardPlay();
        this.sendAction({ type: "prompt_response", target: item.dataset.promptTarget });
      };
    }
    // 5. Choose Stage 2 in hand for Rare Candy
    else if (prompt.type === "choose_hand_stage2") {
      subEl.textContent = "진화시킬 2진화 포켓몬을 클릭하세요.";
      gridEl.innerHTML = (prompt.options || [])
        .map((o) => {
          const c = this.cards[o.card_id];
          return `<div style="cursor:pointer;" data-prompt-uid="${escapeHtml(o.uid)}">${renderScanCardTileHTML(c, "", false, true)}</div>`;
        })
        .join("");
      gridEl.onclick = (e) => {
        const item = e.target.closest("[data-prompt-uid]");
        if (!item) return;
        sfx.evolve();
        this.sendAction({ type: "prompt_response", uid: item.dataset.promptUid });
      };
    }
    // 6. Choose Card from Deck or Discard (with Prize-Check view for full-deck searches!)
    else if (prompt.type === "choose_card" || prompt.type === "choose_discard_card") {
      const hasDeckOther = Array.isArray(prompt.deck_other_cards);
      subEl.textContent = hasDeckOther
        ? `조건에 맞는 카드 1장을 클릭해 선택하세요. 아래에서 남은 덱 전체(${prompt.deck_total ?? ""}장)도 프라이즈 체크용으로 확인할 수 있습니다.`
        : "원하는 카드 1장을 클릭하세요.";

      const selectableHTML = (prompt.options || [])
        .map((o) => {
          const c = this.cards[o.card_id];
          const cntBadge =
            o.count && o.count >= 1 && hasDeckOther
              ? `<div class="deck-count-pill">×${o.count}</div>`
              : "";
          return `<div style="cursor:pointer;" data-prompt-cid="${escapeHtml(o.card_id)}">${renderScanCardTileHTML(c, cntBadge, false, true)}</div>`;
        })
        .join("");

      let otherHTML = "";
      if (hasDeckOther && prompt.deck_other_cards.length > 0) {
        otherHTML = `
          <div class="deck-search-divider">
            🔍 덱의 나머지 카드 (프라이즈 체크용 · 선택 불가)
          </div>
          ${prompt.deck_other_cards
            .map((o) => {
              const c = this.cards[o.card_id];
              const cntBadge = `<div class="deck-count-pill muted">×${o.count || 1}</div>`;
              return `<div class="deck-preview-disabled" title="조건에 맞지 않아 선택할 수 없습니다 (프라이즈 체크용)">${renderScanCardTileHTML(c, cntBadge, false, true)}</div>`;
            })
            .join("")}
        `;
      }

      gridEl.innerHTML = selectableHTML + otherHTML;
      gridEl.onclick = (e) => {
        const item = e.target.closest("[data-prompt-cid]");
        if (!item) return;
        sfx.cardPlay();
        this.sendAction({ type: "prompt_response", card_id: item.dataset.promptCid });
      };
      if (prompt.allow_skip) {
        footerEl.innerHTML = `<button class="btn btn-outline btn-sm" id="btn-prompt-skip">선택하지 않고 넘기기</button>`;
        document.getElementById("btn-prompt-skip").onclick = () => {
          this.sendAction({ type: "prompt_response", card_id: "skip" });
        };
      }
    }
    // 6-A. Generic option choice (card effects: choose a Pokémon / card / mode)
    else if (prompt.type === "choose_option") {
      const opts = prompt.options || [];
      subEl.textContent = "효과의 대상을 선택하세요.";
      gridEl.innerHTML = opts
        .map((o, i) => {
          const c = o.card_id ? this.cards[o.card_id] : null;
          if (c) {
            return `<div style="cursor:pointer;display:flex;flex-direction:column;align-items:center;gap:4px;" data-opt-idx="${i}">
              ${renderScanCardTileHTML(c, "", false, true)}
              <div style="font-size:12px;text-align:center;">${escapeHtml(o.label || c.name)}</div>
            </div>`;
          }
          const cls = o.value === "skip" || o.value === "end" || o.value === "no" ? "btn-outline" : "btn-primary";
          return `<button class="btn ${cls}" style="grid-column:span 2;padding:12px;" data-opt-idx="${i}">${escapeHtml(o.label ?? String(o.value))}</button>`;
        })
        .join("");
      gridEl.onclick = (e) => {
        const item = e.target.closest("[data-opt-idx]");
        if (!item) return;
        const o = opts[Number(item.dataset.optIdx)];
        if (!o) return;
        sfx.cardPlay();
        this.sendAction({ type: "prompt_response", value: o.value });
      };
    }
    // 6-B. Choose Field Basic Energies to Discard (Raging Bolt ex - Bellowing Thunder)
    else if (prompt.type === "choose_field_energies") {
      const dmgPer = prompt.damage_per_energy || 70;
      const selCount = this.fieldEnergySelection.size;
      subEl.textContent = `내 필드의 포켓몬에 붙은 기본 에너지를 원하는 만큼 클릭해 트래쉬하세요 — 현재 ${selCount}장 선택 (예상 기본 데미지: ${dmgPer} × ${selCount} = ${
        dmgPer * selCount
      })`;

      const groupsHTML = (prompt.sources || [])
        .map((src) => {
          const pkmCard = this.cards[src.pokemon_card_id];
          const roleLabel = src.is_active ? "⚔️ 배틀필드" : "🪑 벤치";
          const chips = (src.energies || [])
            .map((en) => {
              const sel = this.fieldEnergySelection.has(en.uid);
              const icon = TYPE_ICONS[en.energy_type] || "⚡";
              return `
                <button type="button"
                        class="field-energy-chip ${sel ? "selected" : ""}"
                        data-field-energy-uid="${escapeHtml(en.uid)}">
                  <span class="fe-icon">${icon}</span>
                  <span class="fe-name">${escapeHtml(en.name)}</span>
                  <span class="fe-check">${sel ? "✅" : "○"}</span>
                </button>
              `;
            })
            .join("");

          return `
            <div class="field-energy-group">
              <div class="field-energy-group-head">
                <span class="fe-role-badge ${src.is_active ? "active" : ""}">${roleLabel}</span>
                <strong>${escapeHtml(pkmCard?.name || src.pokemon_name)}</strong>
                <span class="fe-count">기본 에너지 ${src.energies.length}장</span>
              </div>
              <div class="field-energy-chips">${chips}</div>
            </div>
          `;
        })
        .join("");

      gridEl.innerHTML = `<div class="field-energy-groups">${groupsHTML}</div>`;
      gridEl.onclick = (e) => {
        const btn = e.target.closest("[data-field-energy-uid]");
        if (!btn) return;
        const uid = btn.dataset.fieldEnergyUid;
        if (this.fieldEnergySelection.has(uid)) this.fieldEnergySelection.delete(uid);
        else this.fieldEnergySelection.add(uid);
        sfx.click();
        this._renderPromptModal(prompt);
      };

      footerEl.innerHTML = `
        <button class="btn btn-outline btn-sm" id="btn-fe-clear" ${selCount === 0 ? "disabled" : ""}>선택 초기화</button>
        <button class="btn btn-gold" id="btn-fe-confirm">⚡ 선택한 ${selCount}장 트래쉬 후 공격 (${dmgPer * selCount} 데미지)</button>
      `;
      document.getElementById("btn-fe-clear").onclick = () => {
        this.fieldEnergySelection.clear();
        sfx.click();
        this._renderPromptModal(prompt);
      };
      document.getElementById("btn-fe-confirm").onclick = () => {
        const uids = Array.from(this.fieldEnergySelection);
        this.fieldEnergySelection.clear();
        sfx.cardPlay();
        this.sendAction({ type: "prompt_response", energy_uids: uids });
      };
    }
    // 7. Discard N Hand Cards (Ultra Ball / Secret Box / Zoroark Trade)
    else if (prompt.type === "discard_hand_cards") {
      const req = prompt.count || 2;
      subEl.textContent = `패에서 트래쉬할 카드 ${req}장을 선택하세요 (${this.discardSelection.size}/${req}).`;
      gridEl.innerHTML = (prompt.options || [])
        .map((o) => {
          const c = this.cards[o.card_id];
          const sel = this.discardSelection.has(o.uid);
          const badge = `<div style="text-align:center;font-weight:800;font-size:0.72rem;color:${
            sel ? "#34d399" : "#94a3b8"
          };">${sel ? "✅ 선택됨" : "클릭 선택"}</div>`;
          return `<div style="cursor:pointer;${
            sel ? "outline:3px solid #34d399;border-radius:12px;" : ""
          }" data-discard-uid="${escapeHtml(o.uid)}">${renderScanCardTileHTML(c, badge, false, true)}</div>`;
        })
        .join("");

      gridEl.onclick = (e) => {
        const item = e.target.closest("[data-discard-uid]");
        if (!item) return;
        const uid = item.dataset.discardUid;
        if (this.discardSelection.has(uid)) this.discardSelection.delete(uid);
        else if (this.discardSelection.size < req) this.discardSelection.add(uid);
        sfx.click();
        this._renderPromptModal(prompt);
      };

      footerEl.innerHTML = `<button class="btn btn-primary" id="btn-confirm-discard" ${
        this.discardSelection.size === req ? "" : "disabled"
      }>선택한 ${req}장 트래쉬 확정</button>`;
      document.getElementById("btn-confirm-discard").onclick = () => {
        const uids = Array.from(this.discardSelection);
        this.discardSelection.clear();
        sfx.cardPlay();
        this.sendAction({ type: "prompt_response", uids });
      };
    }

    modal.classList.remove("hidden");
  }

  _showTurnSplash(isMyTurn, turnNumber) {
    const overlay = document.getElementById("turn-splash-overlay");
    const textEl = document.getElementById("turn-splash-text");
    const subEl = document.getElementById("turn-splash-sub");
    if (!overlay || !textEl || !subEl) return;

    if (this._turnSplashTimer) {
      clearTimeout(this._turnSplashTimer);
      this._turnSplashTimer = null;
    }

    textEl.textContent = isMyTurn ? "내 턴" : "상대 턴";
    subEl.textContent = `TURN ${turnNumber} · ${isMyTurn ? "YOUR TURN" : "OPPONENT'S TURN"}`;

    overlay.classList.remove("hidden", "my-turn", "opp-turn", "animate");
    overlay.classList.add(isMyTurn ? "my-turn" : "opp-turn");
    void overlay.offsetWidth;
    overlay.classList.add("animate");

    this._turnSplashTimer = setTimeout(() => {
      overlay.classList.add("hidden");
      overlay.classList.remove("animate");
      this._turnSplashTimer = null;
    }, 1750);
  }

  _playLastEventEffect(ev, state) {
    if (ev.type === "attack") {
      const heavy = (ev.damage || 0) >= 120;
      sfx.attack(heavy);

      const targetContainerId = ev.attacker_pid === state.viewer_pid ? "opp-active-slot" : "my-active-slot";
      const container = document.getElementById(targetContainerId);
      if (container && ev.damage > 0) {
        const pop = document.createElement("div");
        pop.className = "floating-dmg";
        pop.textContent = `-${ev.damage}${ev.is_weak ? " 약점×2!" : ""}`;
        container.appendChild(pop);
        setTimeout(() => pop.remove(), 1300);
      }
      if (heavy) {
        const arena = document.getElementById("battle-arena");
        arena.classList.remove("arena-shake");
        void arena.offsetWidth;
        arena.classList.add("arena-shake");
      }
    } else if (ev.type === "ko") {
      sfx.ko();
    } else if (ev.type === "evolve") {
      sfx.evolve();
    } else if (ev.type === "energy_attach") {
      sfx.energy();
    }
  }
}
