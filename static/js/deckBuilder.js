// Full H · I · J 3,227-Card Deck Builder with Pagination, ACE SPEC Rule, and Deduplication Toggle

import { escapeHtml, openCardDetailModal, renderScanCardTileHTML, SUBTYPE_KO, TYPE_ICONS } from "./cardRenderer.js";
import { sfx } from "./sound.js";

const STORAGE_CUSTOM_DECKS = "ptcg_hij_custom_decks_v2";
const STORAGE_ACTIVE_DECK_ID = "ptcg_hij_active_deck_v2";
const BATCH_SIZE = 60;

const TYPE_TO_BASIC_ENERGY = {
  Grass: "energy-grass",
  Fire: "energy-fire",
  Water: "energy-water",
  Lightning: "energy-lightning",
  Psychic: "energy-psychic",
  Fighting: "energy-fighting",
  Darkness: "energy-darkness",
  Metal: "energy-metal",
};

export class DeckManager {
  constructor(catalogCards, presetDecks, onDeckListChanged, showToast) {
    this.cards = catalogCards;
    this.allCardsArray = Object.values(catalogCards);
    this.presetDecks = presetDecks;
    this.onDeckListChanged = onDeckListChanged;
    this.showToast = showToast;

    this.customDecks = this._loadCustomDecks();
    this.activeDeckId = localStorage.getItem(STORAGE_ACTIVE_DECK_ID) || presetDecks[0]?.id || "";

    this.editingDeckId = this.activeDeckId;
    this.workingName = "";
    this.workingCards = [];

    // Filter & Infinite-Scroll state
    this.filterReg = "all";
    this.filterCat = "all";
    this.filterType = "all";
    this.filterStage = "all";
    this.dedupPrints = true;
    this.searchQuery = "";
    this.renderedCount = 0;
    this.filteredList = [];
    this._draggingPayload = null;

    this._loadDeckIntoEditor(this.editingDeckId);
    this._bindEvents();
  }

  _loadCustomDecks() {
    try {
      const raw = localStorage.getItem(STORAGE_CUSTOM_DECKS);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }

  _saveCustomDecks() {
    localStorage.setItem(STORAGE_CUSTOM_DECKS, JSON.stringify(this.customDecks));
  }

  getAllDecks() {
    return [
      ...this.presetDecks.map((d) => ({ ...d, isPreset: true })),
      ...this.customDecks.map((d) => ({ ...d, isPreset: false })),
    ];
  }

  getDeckById(id) {
    return this.getAllDecks().find((d) => d.id === id) || this.getAllDecks()[0];
  }

  getActiveDeck() {
    const deck = this.getDeckById(this.activeDeckId);
    if (deck) {
      this.activeDeckId = deck.id;
      localStorage.setItem(STORAGE_ACTIVE_DECK_ID, deck.id);
    }
    return deck;
  }

  setActiveDeckId(id) {
    if (this.getDeckById(id)) {
      this.activeDeckId = id;
      localStorage.setItem(STORAGE_ACTIVE_DECK_ID, id);
      this.onDeckListChanged?.();
    }
  }

  validateDeckClient(cardIds) {
    if (!Array.isArray(cardIds)) return { ok: false, reason: "형식 오류" };
    if (cardIds.length !== 60) {
      const diff = 60 - cardIds.length;
      return { ok: false, reason: diff > 0 ? `${diff}장 부족` : `${-diff}장 초과` };
    }
    let hasBasic = false;
    let aceCount = 0;
    const canonCounts = {};

    for (const cid of cardIds) {
      const c = this.cards[cid];
      if (!c) return { ok: false, reason: "미지원 카드 포함" };
      if (c.category === "pokemon" && c.stage === "basic") hasBasic = true;
      if (c.is_ace_spec) {
        aceCount++;
        if (aceCount > 1) return { ok: false, reason: "ACE SPEC 1장 초과" };
      }
      if (!c.unlimited_copies) {
        canonCounts[c.en_name] = (canonCounts[c.en_name] || 0) + 1;
        if (canonCounts[c.en_name] > 4) {
          return { ok: false, reason: `'${c.name}' 4장 초과` };
        }
      }
    }
    if (!hasBasic) return { ok: false, reason: "기본 포켓몬 최소 1장 필요" };
    return { ok: true, reason: "H·I·J 출전 가능 (60/60)" };
  }

  _loadDeckIntoEditor(deckId) {
    const d = this.getDeckById(deckId);
    if (!d) return;
    this.editingDeckId = d.id;
    this.workingName = d.name;
    this.workingCards = [...d.cards];
  }

  _countByCardId(cid) {
    let n = 0;
    for (const id of this.workingCards) if (id === cid) n++;
    return n;
  }

  _countByEnName(enName) {
    let n = 0;
    for (const id of this.workingCards) {
      if (this.cards[id]?.en_name === enName) n++;
    }
    return n;
  }

  _countAceSpecs() {
    let n = 0;
    for (const id of this.workingCards) {
      if (this.cards[id]?.is_ace_spec) n++;
    }
    return n;
  }

  addCard(cid) {
    const card = this.cards[cid];
    if (!card) return;
    if (this.workingCards.length >= 60) {
      this.showToast("덱은 최대 60장까지만 넣을 수 있습니다.", "warn");
      return;
    }
    if (card.is_ace_spec && this._countAceSpecs() >= 1) {
      this.showToast("ACE SPEC 카드는 덱 전체를 통틀어 1장만 넣을 수 있습니다!", "warn");
      return;
    }
    if (!card.unlimited_copies && this._countByEnName(card.en_name) >= 4) {
      this.showToast(`'${card.name}' 카드는 일러스트가 달라도 합쳐서 최대 4장까지만 넣을 수 있습니다.`, "warn");
      return;
    }
    sfx.click();
    this.workingCards.push(cid);
    this.renderEditorSidebar();
    this._updateRenderedCardCounts();
  }

  _countByFuncGroup(fg) {
    if (!fg) return 0;
    let n = 0;
    for (const id of this.workingCards) {
      if (this.cards[id]?.func_group === fg) n++;
    }
    return n;
  }

  removeCard(cid) {
    let idx = this.workingCards.lastIndexOf(cid);
    if (idx === -1 && this.dedupPrints) {
      const fg = this.cards[cid]?.func_group;
      if (fg) {
        for (let i = this.workingCards.length - 1; i >= 0; i--) {
          if (this.cards[this.workingCards[i]]?.func_group === fg) {
            idx = i;
            break;
          }
        }
      }
    }
    if (idx === -1) return;
    sfx.click();
    this.workingCards.splice(idx, 1);
    this.renderEditorSidebar();
    this._updateRenderedCardCounts();
  }

  autoFillRecommendedEnergy() {
    const remaining = 60 - this.workingCards.length;
    if (remaining <= 0) {
      this.showToast("이미 덱이 60장입니다!", "info");
      return;
    }

    const typeWeights = {};
    for (const cid of this.workingCards) {
      const c = this.cards[cid];
      if (c?.category === "pokemon") {
        // Check attack energy costs first for Dragon/multi-type accuracy!
        for (const atk of c.attacks || []) {
          for (const costType of atk.cost || []) {
            if (TYPE_TO_BASIC_ENERGY[costType]) {
              typeWeights[costType] = (typeWeights[costType] || 0) + 1;
            }
          }
        }
        if (TYPE_TO_BASIC_ENERGY[c.type]) {
          typeWeights[c.type] = (typeWeights[c.type] || 0) + 1;
        }
      }
    }

    const entries = Object.entries(typeWeights).sort((a, b) => b[1] - a[1]);
    if (!entries.length) {
      for (let i = 0; i < remaining; i++) this.workingCards.push("energy-fire");
    } else {
      const topEntries = entries.slice(0, 3);
      const totalW = topEntries.reduce((acc, [, w]) => acc + w, 0);
      let added = 0;
      topEntries.forEach(([t, w], idx) => {
        const share = idx === topEntries.length - 1 ? remaining - added : Math.round((w / totalW) * remaining);
        const eId = TYPE_TO_BASIC_ENERGY[t];
        for (let k = 0; k < share && added < remaining; k++) {
          this.workingCards.push(eId);
          added++;
        }
      });
      while (added < remaining) {
        this.workingCards.push(TYPE_TO_BASIC_ENERGY[topEntries[0][0]]);
        added++;
      }
    }

    sfx.energy();
    this.renderEditorSidebar();
    this._updateRenderedCardCounts();
    this.showToast(`공격 코스트 기반 추천 기본 에너지 ${remaining}장을 자동으로 채웠습니다!`, "success");
  }

  saveCurrentDeck() {
    const name = (document.getElementById("builder-deck-name").value || "").trim() || "커스텀 H·I·J 덱";
    this.workingName = name;

    const v = this.validateDeckClient(this.workingCards);
    if (!v.ok) {
      this.showToast(`덱 저장 불가: ${v.reason}`, "error");
      return;
    }

    const currentDeck = this.getDeckById(this.editingDeckId);
    let savedId = this.editingDeckId;

    if (!currentDeck || currentDeck.isPreset) {
      savedId = "custom-" + Date.now();
      const customName = currentDeck?.isPreset && name === currentDeck.name ? `${name} (커스텀)` : name;
      this.workingName = customName;
      this.customDecks.push({
        id: savedId,
        name: customName,
        description: "직접 구성한 60장 H·I·J 스탠다드 덱입니다.",
        cards: [...this.workingCards],
      });
    } else {
      const target = this.customDecks.find((d) => d.id === savedId);
      if (target) {
        target.name = name;
        target.cards = [...this.workingCards];
      }
    }

    this._saveCustomDecks();
    this.editingDeckId = savedId;
    this.setActiveDeckId(savedId);
    this.renderAll();
    sfx.cardPlay();
    this.showToast(`'${this.workingName}' 저장 및 출전 덱 설정 완료!`, "success");
  }

  _bindEvents() {
    document.getElementById("catalog-search").addEventListener("input", (e) => {
      this.searchQuery = e.target.value.trim().toLowerCase();
      this.recomputeAndRenderCatalog();
    });

    document.getElementById("catalog-reg-filter").addEventListener("change", (e) => {
      this.filterReg = e.target.value;
      this.recomputeAndRenderCatalog();
    });

    document.getElementById("chk-dedup-prints").addEventListener("change", (e) => {
      this.dedupPrints = e.target.checked;
      this.recomputeAndRenderCatalog();
    });

    document.getElementById("catalog-cat-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-cat]");
      if (!btn) return;
      document.querySelectorAll("#catalog-cat-tabs .chip").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      this.filterCat = btn.dataset.cat;
      this.recomputeAndRenderCatalog();
    });

    document.getElementById("catalog-type-chips").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-type]");
      if (!btn) return;
      document.querySelectorAll("#catalog-type-chips .type-chip").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      this.filterType = btn.dataset.type;
      this.recomputeAndRenderCatalog();
    });

    document.getElementById("catalog-stage-filter").addEventListener("change", (e) => {
      this.filterStage = e.target.value;
      this.recomputeAndRenderCatalog();
    });

    const catalogGrid = document.getElementById("catalog-grid");
    const deckSidebar = document.querySelector(".deck-sidebar");
    const deckListEl = document.getElementById("builder-card-list");

    // Infinite scroll on mouse wheel / scroll
    catalogGrid.addEventListener("scroll", () => {
      if (this.renderedCount < this.filteredList.length) {
        if (catalogGrid.scrollTop + catalogGrid.clientHeight >= catalogGrid.scrollHeight - 420) {
          this._appendNextBatch();
        }
      }
    });

    // Catalog: Left-click = Card Detail, +/- buttons = Add/Remove
    catalogGrid.addEventListener("click", (e) => {
      const addBtn = e.target.closest("[data-add-card]");
      if (addBtn) {
        this.addCard(addBtn.dataset.addCard);
        return;
      }
      const remBtn = e.target.closest("[data-rem-card]");
      if (remBtn) {
        this.removeCard(remBtn.dataset.remCard);
        return;
      }
      const tile = e.target.closest("[data-card-id]");
      if (tile) {
        openCardDetailModal(this.cards[tile.dataset.cardId]);
      }
    });

    // Catalog: Right-click = Add 1 copy to Deck!
    catalogGrid.addEventListener("contextmenu", (e) => {
      const tile = e.target.closest("[data-card-id]");
      if (!tile) return;
      e.preventDefault();
      this.addCard(tile.dataset.cardId);
    });

    // Catalog: Drag Start -> Drop onto Deck Sidebar to Add!
    catalogGrid.addEventListener("dragstart", (e) => {
      const tile = e.target.closest("[data-card-id]");
      if (!tile) return;
      const cid = tile.dataset.cardId;
      this._draggingPayload = { src: "catalog", cid };
      e.dataTransfer.effectAllowed = "copy";
      e.dataTransfer.setData("text/plain", JSON.stringify(this._draggingPayload));
      deckSidebar?.classList.add("deck-drop-ready");
    });

    catalogGrid.addEventListener("dragend", () => {
      this._draggingPayload = null;
      deckSidebar?.classList.remove("deck-drop-ready", "deck-drop-over");
      catalogGrid.classList.remove("catalog-drop-ready", "catalog-drop-over");
    });

    // Deck List: Left-click = Card Detail, +/- buttons = Add/Remove
    deckListEl.addEventListener("click", (e) => {
      const addBtn = e.target.closest("[data-add-card]");
      if (addBtn) {
        this.addCard(addBtn.dataset.addCard);
        return;
      }
      const remBtn = e.target.closest("[data-rem-card]");
      if (remBtn) {
        this.removeCard(remBtn.dataset.remCard);
        return;
      }
      const inspectEl = e.target.closest("[data-inspect-card], [data-deck-cid]");
      if (inspectEl) {
        const cid = inspectEl.dataset.inspectCard || inspectEl.dataset.deckCid;
        openCardDetailModal(this.cards[cid]);
      }
    });

    // Deck List: Right-click = Remove 1 copy from Deck!
    deckListEl.addEventListener("contextmenu", (e) => {
      const row = e.target.closest("[data-deck-cid]");
      if (!row) return;
      e.preventDefault();
      this.removeCard(row.dataset.deckCid);
    });

    // Deck List: Drag Start -> Drop onto Catalog to Remove!
    deckListEl.addEventListener("dragstart", (e) => {
      const row = e.target.closest("[data-deck-cid]");
      if (!row) return;
      const cid = row.dataset.deckCid;
      this._draggingPayload = { src: "deck", cid };
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", JSON.stringify(this._draggingPayload));
      catalogGrid.classList.add("catalog-drop-ready");
    });

    deckListEl.addEventListener("dragend", () => {
      this._draggingPayload = null;
      deckSidebar?.classList.remove("deck-drop-ready", "deck-drop-over");
      catalogGrid.classList.remove("catalog-drop-ready", "catalog-drop-over");
    });

    // Drop target: Deck Sidebar (accepts catalog cards to add)
    if (deckSidebar) {
      deckSidebar.addEventListener("dragover", (e) => {
        if (this._draggingPayload?.src === "catalog") {
          e.preventDefault();
          e.dataTransfer.dropEffect = "copy";
          deckSidebar.classList.add("deck-drop-over");
        }
      });
      deckSidebar.addEventListener("dragleave", (e) => {
        if (!deckSidebar.contains(e.relatedTarget)) {
          deckSidebar.classList.remove("deck-drop-over");
        }
      });
      deckSidebar.addEventListener("drop", (e) => {
        deckSidebar.classList.remove("deck-drop-ready", "deck-drop-over");
        let payload = this._draggingPayload;
        if (!payload) {
          try {
            payload = JSON.parse(e.dataTransfer.getData("text/plain"));
          } catch {
            return;
          }
        }
        if (payload?.src === "catalog" && payload.cid) {
          e.preventDefault();
          this.addCard(payload.cid);
        }
      });
    }

    // Drop target: Catalog Grid (accepts deck rows to remove)
    catalogGrid.addEventListener("dragover", (e) => {
      if (this._draggingPayload?.src === "deck") {
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        catalogGrid.classList.add("catalog-drop-over");
      }
    });
    catalogGrid.addEventListener("dragleave", (e) => {
      if (!catalogGrid.contains(e.relatedTarget)) {
        catalogGrid.classList.remove("catalog-drop-over");
      }
    });
    catalogGrid.addEventListener("drop", (e) => {
      catalogGrid.classList.remove("catalog-drop-ready", "catalog-drop-over");
      let payload = this._draggingPayload;
      if (!payload) {
        try {
          payload = JSON.parse(e.dataTransfer.getData("text/plain"));
        } catch {
          return;
        }
      }
      if (payload?.src === "deck" && payload.cid) {
        e.preventDefault();
        this.removeCard(payload.cid);
      }
    });

    document.getElementById("builder-deck-select").addEventListener("change", (e) => {
      this._loadDeckIntoEditor(e.target.value);
      this.renderAll();
    });

    document.getElementById("btn-new-empty-deck").addEventListener("click", () => {
      this.editingDeckId = "new-unsaved";
      this.workingName = `나만의 H·I·J 덱 #${this.customDecks.length + 1}`;
      this.workingCards = [];
      this.renderAll();
      this.showToast("빈 덱을 생성했습니다. 3,227장의 H·I·J 카드로 덱을 완성해보세요!", "info");
    });

    document.getElementById("btn-clone-deck").addEventListener("click", () => {
      const newId = "custom-" + Date.now();
      const cloneName = `${this.workingName} (복제)`.slice(0, 32);
      this.customDecks.push({
        id: newId,
        name: cloneName,
        description: "복제하여 편집한 60장 H·I·J 덱입니다.",
        cards: [...this.workingCards],
      });
      this._saveCustomDecks();
      this._loadDeckIntoEditor(newId);
      this.renderAll();
      this.onDeckListChanged?.();
      this.showToast(`'${cloneName}' 복제 완료!`, "success");
    });

    document.getElementById("btn-delete-deck").addEventListener("click", () => {
      const cur = this.getDeckById(this.editingDeckId);
      if (!cur || cur.isPreset) {
        this.showToast("기본 프리셋 티어 덱은 삭제할 수 없습니다.", "warn");
        return;
      }
      this.customDecks = this.customDecks.filter((d) => d.id !== cur.id);
      this._saveCustomDecks();
      const fallback = this.presetDecks[0].id;
      if (this.activeDeckId === cur.id) this.setActiveDeckId(fallback);
      this._loadDeckIntoEditor(fallback);
      this.renderAll();
      this.onDeckListChanged?.();
      this.showToast("커스텀 덱을 삭제했습니다.", "info");
    });

    document.getElementById("btn-autofill-energy").addEventListener("click", () => {
      this.autoFillRecommendedEnergy();
    });

    document.getElementById("btn-clear-deck").addEventListener("click", () => {
      this.workingCards = [];
      this.renderAll();
    });

    document.getElementById("btn-save-deck").addEventListener("click", () => {
      this.saveCurrentDeck();
    });

    document.getElementById("btn-export-deck").addEventListener("click", async () => {
      const payload = {
        name: document.getElementById("builder-deck-name").value || this.workingName,
        cards: this.workingCards,
      };
      const code = btoa(unescape(encodeURIComponent(JSON.stringify(payload))));
      try {
        await navigator.clipboard.writeText(code);
        this.showToast("덱 코드가 클립보드에 복사되었습니다!", "success");
      } catch {
        prompt("아래 덱 코드를 복사하세요:", code);
      }
    });

    document.getElementById("btn-import-deck").addEventListener("click", () => {
      const code = prompt("불러올 H·I·J 덱 코드를 붙여넣어 주세요:");
      if (!code) return;
      try {
        const parsed = JSON.parse(decodeURIComponent(escape(atob(code.trim()))));
        if (!Array.isArray(parsed.cards)) throw new Error("형식 오류");
        const validCards = parsed.cards.filter((cid) => Boolean(this.cards[cid]));
        this.editingDeckId = "new-unsaved";
        this.workingName = String(parsed.name || "불러온 덱").slice(0, 32);
        this.workingCards = validCards.slice(0, 60);
        this.renderAll();
        this.showToast(`'${this.workingName}' (${this.workingCards.length}장) 로드 완료!`, "success");
      } catch {
        this.showToast("유효하지 않은 덱 코드입니다.", "error");
      }
    });
  }

  renderAll() {
    this.renderDeckSelectDropdown();
    this.renderEditorSidebar();
    this.recomputeAndRenderCatalog();
  }

  renderDeckSelectDropdown() {
    const sel = document.getElementById("builder-deck-select");
    const all = this.getAllDecks();
    let html = "";
    if (this.editingDeckId === "new-unsaved") {
      html += `<option value="new-unsaved" selected>✨ ${escapeHtml(this.workingName)} (작성 중)</option>`;
    }
    html += all
      .map(
        (d) =>
          `<option value="${escapeHtml(d.id)}" ${d.id === this.editingDeckId ? "selected" : ""}>${
            d.isPreset ? "⭐ " : "🛠️ "
          }${escapeHtml(d.name)}</option>`
      )
      .join("");
    sel.innerHTML = html;
  }

  recomputeAndRenderCatalog() {
    const seenFuncGroups = new Set();
    const q = this.searchQuery;

    this.filteredList = this.allCardsArray.filter((c) => {
      if (this.filterReg !== "all" && c.regulation_mark !== this.filterReg) return false;

      if (this.filterCat !== "all") {
        if (this.filterCat === "pokemon" && c.category !== "pokemon") return false;
        if (this.filterCat === "energy" && c.category !== "energy") return false;
        if (this.filterCat === "ace" && !c.is_ace_spec) return false;
        if (["item", "supporter", "tool", "stadium"].includes(this.filterCat)) {
          if (c.category !== "trainer" || c.subtype !== this.filterCat) return false;
        }
      }

      if (this.filterType !== "all") {
        const ct = c.category === "pokemon" ? c.type : c.category === "energy" ? c.energy_type : null;
        if (ct !== this.filterType) return false;
      }

      if (this.filterStage !== "all") {
        if (c.category !== "pokemon") return false;
        if (this.filterStage === "ex" && !c.is_ex) return false;
        if (this.filterStage === "tera" && !c.is_tera) return false;
        if (this.filterStage === "mega" && !c.is_mega) return false;
        if (this.filterStage === "ancient" && !c.is_ancient) return false;
        if (this.filterStage === "future" && !c.is_future) return false;
        if (["basic", "stage1", "stage2"].includes(this.filterStage) && c.stage !== this.filterStage) return false;
      }

      if (q) {
        const hay = [
          c.name,
          c.en_name,
          c.text || "",
          c.en_text || "",
          c.set_name || "",
          ...(c.abilities || []).map((a) => `${a.name} ${a.en_name} ${a.text} ${a.en_text}`),
          ...(c.attacks || []).map((a) => `${a.name} ${a.en_name} ${a.text} ${a.en_text}`),
        ]
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }

      if (this.dedupPrints && c.func_group) {
        if (seenFuncGroups.has(c.func_group)) return false;
        seenFuncGroups.add(c.func_group);
      }

      return true;
    });

    this.renderCatalogPage();
  }

  _renderCatalogTileHTML(card) {
    const countShown = this.dedupPrints ? this._countByFuncGroup(card.func_group) : this._countByCardId(card.id);
    const countName = this._countByEnName(card.en_name);
    const maxLabel = card.unlimited_copies ? "∞" : card.is_ace_spec ? "1(ACE)" : "4";
    const footer = `
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span class="tile-deck-count" data-tile-count="${escapeHtml(card.id)}" style="font-size:0.69rem;color:var(--text-muted);">덱: <strong style="color:#fff;">${countShown}</strong>${
      countName !== countShown ? `(${countName})` : ""
    }/${maxLabel}</span>
        <div class="deck-list-stepper">
          <button class="step-btn" data-rem-card="${escapeHtml(card.id)}">−</button>
          <button class="step-btn" data-add-card="${escapeHtml(card.id)}">+</button>
        </div>
      </div>
    `;
    const html = renderScanCardTileHTML(card, footer);
    return html.replace(
      '<div class="scan-card-tile ',
      '<div draggable="true" title="좌클릭: 정보 · 우클릭/드래그: 덱에 추가" class="scan-card-tile '
    );
  }

  _appendNextBatch() {
    const grid = document.getElementById("catalog-grid");
    const total = this.filteredList.length;
    if (this.renderedCount >= total) return;

    const nextEnd = Math.min(total, this.renderedCount + BATCH_SIZE);
    const slice = this.filteredList.slice(this.renderedCount, nextEnd);
    const html = slice.map((card) => this._renderCatalogTileHTML(card)).join("");
    grid.insertAdjacentHTML("beforeend", html);
    this.renderedCount = nextEnd;

    document.getElementById("catalog-result-info").textContent = `조건 일치 ${total.toLocaleString()}장 · 표시 중 ${this.renderedCount.toLocaleString()}장 (전체 ${this.allCardsArray.length.toLocaleString()}장 DB)`;
  }

  _updateRenderedCardCounts() {
    const grid = document.getElementById("catalog-grid");
    if (!grid) return;
    grid.querySelectorAll("[data-tile-count]").forEach((el) => {
      const cid = el.dataset.tileCount;
      const card = this.cards[cid];
      if (!card) return;
      const countShown = this.dedupPrints ? this._countByFuncGroup(card.func_group) : this._countByCardId(cid);
      const countName = this._countByEnName(card.en_name);
      const maxLabel = card.unlimited_copies ? "∞" : card.is_ace_spec ? "1(ACE)" : "4";
      el.innerHTML = `덱: <strong style="color:#fff;">${countShown}</strong>${
        countName !== countShown ? `(${countName})` : ""
      }/${maxLabel}`;
    });
  }

  renderCatalogPage(preserveScroll = false) {
    const grid = document.getElementById("catalog-grid");
    const prevScroll = preserveScroll ? grid.scrollTop : 0;
    const prevCount = preserveScroll ? Math.max(BATCH_SIZE, this.renderedCount) : BATCH_SIZE;

    const total = this.filteredList.length;
    const targetEnd = Math.min(total, prevCount);
    const slice = this.filteredList.slice(0, targetEnd);

    grid.innerHTML = slice.map((card) => this._renderCatalogTileHTML(card)).join("");
    this.renderedCount = targetEnd;

    document.getElementById("catalog-result-info").textContent = `조건 일치 ${total.toLocaleString()}장 · 표시 중 ${this.renderedCount.toLocaleString()}장 (전체 ${this.allCardsArray.length.toLocaleString()}장 DB)`;
    grid.scrollTop = prevScroll;
  }

  renderEditorSidebar() {
    document.getElementById("builder-deck-name").value = this.workingName;
    const total = this.workingCards.length;
    document.getElementById("builder-total-count").textContent = `${total} / 60장`;
    document.getElementById("builder-progress-bar").style.width = `${Math.min(100, (total / 60) * 100)}%`;

    const check = this.validateDeckClient(this.workingCards);
    const badge = document.getElementById("builder-valid-badge");
    badge.textContent = check.ok ? "✅ " + check.reason : "⚠️ " + check.reason;
    badge.className = `valid-badge ${check.ok ? "valid" : "invalid"}`;

    let pkmCnt = 0;
    let trnCnt = 0;
    let engCnt = 0;
    let aceCnt = 0;
    const grouped = { pokemon: {}, trainer: {}, energy: {} };

    for (const cid of this.workingCards) {
      const c = this.cards[cid];
      if (!c) continue;
      if (c.is_ace_spec) aceCnt++;
      if (c.category === "pokemon") pkmCnt++;
      else if (c.category === "trainer") trnCnt++;
      else engCnt++;
      grouped[c.category][cid] = (grouped[c.category][cid] || 0) + 1;
    }

    document.getElementById("builder-breakdown").innerHTML = `
      <span>포켓몬 <b>${pkmCnt}</b></span> ·
      <span>트레이너스 <b>${trnCnt}</b></span> ·
      <span>에너지 <b>${engCnt}</b></span> ·
      <span style="color:#f472b6;">ACE SPEC <b>${aceCnt}/1</b></span>
    `;

    const listEl = document.getElementById("builder-card-list");
    const sections = [
      { key: "pokemon", label: `포켓몬 (${pkmCnt})` },
      { key: "trainer", label: `트레이너스 (${trnCnt})` },
      { key: "energy", label: `에너지 (${engCnt})` },
    ];

    let html = "";
    for (const sec of sections) {
      const entries = Object.entries(grouped[sec.key]).sort(([cidA], [cidB]) => {
        const a = this.cards[cidA];
        const b = this.cards[cidB];
        const nameCmp = (a.name || "").localeCompare(b.name || "", "ko");
        if (nameCmp !== 0) return nameCmp;
        return (a.func_group || "").localeCompare(b.func_group || "");
      });
      if (!entries.length) continue;
      html += `<div class="deck-list-group-header">${sec.label}</div>`;
      for (const [cid, cnt] of entries) {
        const c = this.cards[cid];
        const icon =
          c.category === "pokemon"
            ? TYPE_ICONS[c.type] || "🐾"
            : c.category === "energy"
            ? TYPE_ICONS[c.energy_type] || "⚡"
            : c.subtype === "stadium"
            ? "🏟️"
            : c.subtype === "tool"
            ? "🛡️"
            : c.subtype === "supporter"
            ? "🎓"
            : "🎒";
        const aceMark = c.is_ace_spec ? `<span style="color:#f472b6;font-weight:900;font-size:0.66rem;">[ACE]</span>` : "";
        const sameNameCnt = this._countByEnName(c.en_name);
        const altArtTag =
          sameNameCnt > cnt && !c.unlimited_copies
            ? `<span style="color:#94a3b8;font-size:0.64rem;margin-left:3px;">(#${escapeHtml(c.number)})</span>`
            : "";
        html += `
          <div class="deck-list-row" draggable="true" data-deck-cid="${escapeHtml(cid)}" title="좌클릭: 정보 · 우클릭/바깥으로 드래그: 덱에서 제거">
            <div class="deck-list-row-left" data-inspect-card="${escapeHtml(cid)}">
              <span>${icon}</span>
              <span>${escapeHtml(c.name)}${altArtTag} ${aceMark}</span>
            </div>
            <div class="deck-list-stepper">
              <button class="step-btn" data-rem-card="${escapeHtml(cid)}">−</button>
              <strong style="min-width:16px;text-align:center;">${cnt}</strong>
              <button class="step-btn" data-add-card="${escapeHtml(cid)}">+</button>
            </div>
          </div>
        `;
      }
    }

    if (!html) {
      html = `<div style="text-align:center;color:var(--text-muted);font-size:0.8rem;padding:24px 8px;">왼쪽 H·I·J 카탈로그에서 <strong>+</strong> 버튼으로 카드를 담아보세요!</div>`;
    }
    listEl.innerHTML = html;
  }
}
