// Card Scan Rendering, Language-Aware Official Images (KO / EN), All 10 Types & High-Res Detail Modal

const STORAGE_CARD_LANG = "ptcg_card_lang_v1";
let _cardLang = localStorage.getItem(STORAGE_CARD_LANG) === "en" ? "en" : "ko";

export function getCardLang() {
  return _cardLang;
}

export function setCardLang(lang) {
  _cardLang = lang === "en" ? "en" : "ko";
  localStorage.setItem(STORAGE_CARD_LANG, _cardLang);
}

export function getCardImageUrl(card, large = false) {
  if (!card) return "";
  if (_cardLang === "en") {
    return large
      ? card.image_en_large || card.image_large || card.image_en || card.image || card.fallback_image || ""
      : card.image_en || card.image || card.image_ko || card.fallback_image || "";
  }
  return large
    ? card.image_ko_large || card.image_ko || card.image_en_large || card.image_large || card.image || card.fallback_image || ""
    : card.image_ko || card.image_en || card.image || card.fallback_image || "";
}

export const TYPE_ICONS = {
  Grass: "🌿",
  Fire: "🔥",
  Water: "💧",
  Lightning: "⚡",
  Psychic: "🔮",
  Fighting: "✊",
  Darkness: "🌑",
  Metal: "⚙️",
  Dragon: "🐉",
  Colorless: "⭐",
  Rainbow: "🌈",
  Any: "🌈",
};

export const STAGE_KO = {
  basic: "기본",
  stage1: "1진화",
  stage2: "2진화",
};

export const SUBTYPE_KO = {
  item: "아이템",
  supporter: "서포터",
  tool: "포켓몬의 도구",
  stadium: "스타디움",
  basic: "기본 에너지",
  special: "특수 에너지",
};

export const STATUS_KO = {
  poisoned: "독",
  burned: "화상",
  asleep: "잠듦",
  paralyzed: "마비",
  confused: "혼란",
};

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function renderCostIcons(costList = []) {
  if (!costList.length) return `<span class="energy-orb">0</span>`;
  return costList
    .map((t) => `<span class="energy-orb" title="${t}">${TYPE_ICONS[t] || "⭐"}</span>`)
    .join("");
}

export function effectiveEnergyProvidesClient(slot, eInst, catalogCards, state = null) {
  const edef = catalogCards[eInst.card_id];
  if (!edef) return ["Colorless"];
  const enName = edef.en_name;
  if (edef.subtype === "basic") {
    if (eInst.card_id === "energy-grass" && state?.me) {
      const ownSlots = [...(state.me.active ? [state.me.active] : []), ...(state.me.bench || [])];
      const hasWildGrowth = ownSlots.some((s) =>
        (catalogCards[s.card_id]?.abilities || []).some((ab) => ab.en_name === "Wild Growth")
      );
      if (hasWildGrowth) return ["Grass", "Grass"];
    }
    return edef.provides || ["Colorless"];
  }
  if (enName === "Neo Upper Energy") return slot.stage === "stage2" ? ["Any", "Any"] : ["Colorless"];
  if (enName === "Luminous Energy") {
    const others = (slot.attached_energies || []).filter(
      (x) => x.uid !== eInst.uid && catalogCards[x.card_id]?.subtype === "special"
    );
    return others.length > 0 ? ["Colorless"] : ["Any"];
  }
  if (enName === "Prism Energy") return slot.stage === "basic" ? ["Any"] : ["Colorless"];
  if (enName === "Legacy Energy") return ["Any"];
  if (enName === "Ignition Energy") return slot.stage !== "basic" ? ["Colorless", "Colorless", "Colorless"] : ["Colorless"];
  if (enName === "Team Rocket's Energy") return slot.owner === "Team Rocket" ? ["Psychic", "Darkness"] : ["Colorless"];
  return edef.provides || ["Colorless"];
}

export function canPayAttackCostClient(slot, atk, state, catalogCards) {
  const cost = [...(atk.cost || [])];
  const toolDef = slot.attached_tool && !slot.tool_disabled ? catalogCards[slot.attached_tool.card_id] : null;

  if (atk.en_name === "Blood Moon") {
    const oppTaken = state?.opponent?.prizes_taken || 0;
    for (let i = 0; i < oppTaken; i++) {
      const idx = cost.indexOf("Colorless");
      if (idx !== -1) cost.splice(idx, 1);
    }
  }
  if (toolDef?.en_name === "Counter Gain") {
    if ((state?.me?.prize_count || 0) > (state?.opponent?.prize_count || 0)) {
      const idx = cost.indexOf("Colorless");
      if (idx !== -1) cost.splice(idx, 1);
    }
  }
  if (toolDef?.en_name === "Hop's Choice Band" && slot.owner === "Hop") {
    const idx = cost.indexOf("Colorless");
    if (idx !== -1) cost.splice(idx, 1);
  }

  const pool = [];
  for (const e of slot.attached_energies || []) {
    pool.push(...effectiveEnergyProvidesClient(slot, e, catalogCards, state));
  }

  if (toolDef?.en_name === "Sparkling Crystal" && slot.is_tera && cost.length > 0) {
    let removed = false;
    for (let i = 0; i < cost.length; i++) {
      if (cost[i] !== "Colorless" && !pool.includes(cost[i])) {
        cost.splice(i, 1);
        removed = true;
        break;
      }
    }
    if (!removed) {
      const tIdx = cost.findIndex((r) => r !== "Colorless");
      if (tIdx !== -1) cost.splice(tIdx, 1);
      else cost.pop();
    }
  }

  const typedReq = cost.filter((c) => c !== "Colorless");
  const colorlessReq = cost.filter((c) => c === "Colorless").length;
  const rem = [...pool];

  for (const req of typedReq) {
    let idx = rem.indexOf(req);
    if (idx === -1) idx = rem.indexOf("Any");
    if (idx === -1) return false;
    rem.splice(idx, 1);
  }
  return rem.length >= colorlessReq;
}

// Global Korean-first image fallback handler:
// pokemoncard.co.kr hosts some cards as .png/.jpg instead of .webp — try those BEFORE falling back to English!
if (typeof window !== "undefined" && !window.__ptcgImgErr) {
  window.__ptcgImgErr = function (img) {
    const src = img.getAttribute("src") || "";
    const step = img.dataset.fb || "0";
    if (src.includes("wmimages/")) {
      if (step === "0" && /\.webp(\?|$)/i.test(src)) {
        img.dataset.fb = "ko_png";
        img.src = src.replace(/\.webp(\?|$)/i, ".png$1");
        return;
      }
      if ((step === "0" || step === "ko_png") && /\.png(\?|$)/i.test(src)) {
        img.dataset.fb = "ko_jpg";
        img.src = src.replace(/\.png(\?|$)/i, ".jpg$1");
        return;
      }
      if (step === "ko_jpg" && /\.jpg(\?|$)/i.test(src)) {
        img.dataset.fb = "ko_jpeg";
        img.src = src.replace(/\.jpg(\?|$)/i, ".jpeg$1");
        return;
      }
    }
    const altSrc = img.dataset.altSrc || "";
    const fb = img.dataset.fbSrc || "";
    if (step !== "alt" && step !== "fb" && altSrc && src !== altSrc) {
      img.dataset.fb = "alt";
      img.src = altSrc;
      return;
    }
    if (step !== "fb" && fb && src !== fb) {
      img.dataset.fb = "fb";
      img.style.objectFit = "contain";
      img.src = fb;
      return;
    }
    img.style.display = "none";
  };
}

export function renderCardImageTag(card, extraClass = "", eager = false) {
  const src = getCardImageUrl(card, false);
  const altSrc = _cardLang === "ko" ? card.image_en || card.image || "" : card.image_ko || "";
  const fb = card.fallback_image || "";
  const icon =
    card.category === "pokemon"
      ? TYPE_ICONS[card.type] || "🐾"
      : card.category === "energy"
      ? TYPE_ICONS[card.energy_type] || "⚡"
      : "🃏";

  if (!src) {
    return `<span style="font-size:2.2rem;">${icon}</span>`;
  }
  const loadAttr = eager ? `loading="eager" decoding="sync"` : `loading="lazy"`;

  return `<img src="${escapeHtml(src)}" alt="${escapeHtml(card.name)}" class="${extraClass}" data-fb="0" data-alt-src="${escapeHtml(altSrc)}" data-fb-src="${escapeHtml(fb)}" ${loadAttr} draggable="false" onerror="window.__ptcgImgErr(this)" />`;
}

export function renderScanCardTileHTML(card, extraFooterHTML = "", compactHand = false, eager = false) {
  const aceClass = card.is_ace_spec ? "is-ace-spec" : "";
  const megaClass = card.is_mega ? "is-mega" : "";
  const teraClass = card.is_tera ? "is-tera" : "";

  let specialTag = "";
  if (card.is_ace_spec) specialTag = `<span class="special-tag-badge ace">ACE SPEC</span>`;
  else if (card.is_mega) specialTag = `<span class="special-tag-badge mega">메가·3프라이즈</span>`;
  else if (card.is_tera) specialTag = `<span class="special-tag-badge tera">테라스탈</span>`;
  else if (card.category === "trainer") {
    specialTag = `<span class="special-tag-badge">${SUBTYPE_KO[card.subtype] || "트레이너"}</span>`;
  }

  const regBadge =
    card.regulation_mark && card.regulation_mark !== "Basic"
      ? `<span class="reg-mark-badge">${escapeHtml(card.regulation_mark)}</span>`
      : "";

  const rightStat =
    card.category === "pokemon"
      ? `<span style="color:#fef08a;font-size:0.68rem;flex-shrink:0;">${card.hp}${TYPE_ICONS[card.type] || ""}</span>`
      : "";

  return `
    <div class="scan-card-tile ${aceClass} ${megaClass} ${teraClass} ${compactHand ? "compact-hand-tile" : ""}" data-card-id="${escapeHtml(card.id)}">
      <div class="scan-img-box" ${compactHand ? "" : `data-inspect-card="${escapeHtml(card.id)}"`} title="${escapeHtml(card.name)}">
        ${renderCardImageTag(card, "", eager || compactHand)}
        ${regBadge}
        ${specialTag}
      </div>
      <div class="scan-overlay-bottom">
        <div class="scan-title-row" ${compactHand ? "" : `data-inspect-card="${escapeHtml(card.id)}"`}>
          <span class="scan-ko-name">${escapeHtml(card.name)}</span>
          ${rightStat}
        </div>
        ${extraFooterHTML}
      </div>
    </div>
  `;
}

export function openCardDetailModal(card) {
  if (!card) return;
  const modal = document.getElementById("modal-card-detail");
  const box = document.getElementById("card-detail-content");
  const hiResSrc = getCardImageUrl(card, true);

  let metaPills = `<span class="reg-mark-badge" style="position:static;">레귤레이션 ${escapeHtml(card.regulation_mark)}</span>`;
  if (card.set_name) {
    metaPills += ` <span style="font-size:0.76rem;color:var(--text-muted);">[${escapeHtml(card.set_name)} #${escapeHtml(card.number)}]</span>`;
  }
  if (card.is_ace_spec) metaPills += ` <span class="special-tag-badge ace" style="position:static;">ACE SPEC (덱 1장 제한)</span>`;
  if (card.is_mega) metaPills += ` <span class="special-tag-badge mega" style="position:static;">메가진화 ex (3프라이즈)</span>`;
  if (card.is_tera) metaPills += ` <span class="special-tag-badge tera" style="position:static;">테라스탈 (벤치 데미지 무효)</span>`;

  let rightInfo = "";
  if (card.category === "pokemon") {
    const evoStr = card.evolves_from_name
      ? `<div style="font-size:0.82rem;color:#cbd5e1;margin-bottom:8px;">진화 단계: <strong>${STAGE_KO[card.stage]}</strong> (진화 전: <strong>${escapeHtml(
          card.evolves_from_name
        )}</strong>)</div>`
      : `<div style="font-size:0.82rem;color:#cbd5e1;margin-bottom:8px;">진화 단계: <strong>기본 포켓몬</strong></div>`;

    const abilitiesHTML = (card.abilities || [])
      .map(
        (ab) => `
        <div style="background:rgba(250,204,21,0.14);border:1px solid rgba(250,204,21,0.4);border-radius:9px;padding:9px;margin-bottom:8px;">
          <div style="color:#fde047;font-weight:800;font-size:0.85rem;">✨ 특성: ${escapeHtml(ab.name)}</div>
          <div style="font-size:0.8rem;margin-top:4px;line-height:1.45;">${escapeHtml(ab.text || ab.en_text)}</div>
        </div>`
      )
      .join("");

    const attacksHTML = (card.attacks || [])
      .map(
        (a) => `
        <div style="background:rgba(0,0,0,0.35);border:1px solid rgba(255,255,255,0.1);border-radius:9px;padding:9px;margin-bottom:7px;">
          <div style="display:flex;justify-content:space-between;align-items:center;font-weight:800;font-size:0.88rem;">
            <span>${renderCostIcons(a.cost)} &nbsp;${escapeHtml(a.name)}</span>
            <span style="color:#fef08a;font-size:1rem;">${escapeHtml(a.damage_raw || (a.damage > 0 ? a.damage : ""))}</span>
          </div>
          ${a.text ? `<div style="font-size:0.78rem;color:#cbd5e1;margin-top:4px;line-height:1.4;">${escapeHtml(a.text)}</div>` : ""}
        </div>`
      )
      .join("");

    const statsRow = `
      <div style="display:flex;gap:14px;flex-wrap:wrap;font-size:0.8rem;margin-top:10px;padding-top:10px;border-top:1px solid var(--border-subtle);">
        <span>약점: <strong>${card.weakness ? `${TYPE_ICONS[card.weakness]} ×2` : "없음"}</strong></span>
        <span>저항력: <strong>${card.resistance ? `${TYPE_ICONS[card.resistance]} -30` : "없음"}</strong></span>
        <span>후퇴: <strong>${"⭐".repeat(card.retreat_cost || 0) || "0"}</strong></span>
        <span>기절 시 프라이즈: <strong>${card.prize_value}장</strong></span>
      </div>
    `;
    rightInfo = `${evoStr}${abilitiesHTML}${attacksHTML}${statsRow}`;
  } else {
    rightInfo = `
      <div style="font-size:0.82rem;color:var(--accent-blue);font-weight:800;margin-bottom:8px;">
        분류: ${SUBTYPE_KO[card.subtype] || card.category}
      </div>
      <div style="background:rgba(0,0,0,0.35);border-radius:10px;padding:12px;font-size:0.86rem;line-height:1.55;">
        ${escapeHtml(card.text || card.en_text || "")}
      </div>
      ${
        card.en_text && card.en_text !== card.text
          ? `<div style="margin-top:8px;font-size:0.75rem;color:var(--text-muted);line-height:1.45;">원문: ${escapeHtml(card.en_text)}</div>`
          : ""
      }
    `;
  }

  const hiResAlt = _cardLang === "ko" ? card.image_en_large || card.image_large || card.image_en || "" : card.image_ko_large || card.image_ko || "";
  const hiResFb = card.fallback_image || "";

  box.innerHTML = `
    <div style="display:grid;grid-template-columns:250px 1fr;gap:20px;align-items:start;">
      <div style="border-radius:12px;overflow:hidden;background:#090e1a;border:1px solid var(--border-subtle);">
        <img src="${escapeHtml(hiResSrc)}" alt="${escapeHtml(card.name)}" data-fb="0" data-alt-src="${escapeHtml(hiResAlt)}" data-fb-src="${escapeHtml(hiResFb)}" onerror="window.__ptcgImgErr(this)" style="width:100%;display:block;" />
      </div>
      <div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:6px;">${metaPills}</div>
        <h2 style="font-size:1.35rem;margin-bottom:2px;">
          ${escapeHtml(card.name)}
          ${card.hp ? `<span style="color:#fef08a;font-size:1.05rem;margin-left:8px;">HP ${card.hp} ${TYPE_ICONS[card.type] || ""}</span>` : ""}
        </h2>
        <div style="font-size:0.8rem;color:var(--text-muted);margin-bottom:12px;">${escapeHtml(card.en_name)}</div>
        ${rightInfo}
      </div>
    </div>
  `;

  modal.classList.remove("hidden");
}
