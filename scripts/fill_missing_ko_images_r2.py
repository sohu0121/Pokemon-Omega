#!/usr/bin/env python3
"""
Queries pokemoncard.co.kr official card search API for all cards in data/hij_cards.json
currently using /cards/en/ as their image_ko, matches by exact Korean card name +
Korean set symbol (to prevent cross-set HP/effect mismatches!), downloads the official
Korean scan, uploads it to Cloudflare R2 (cards/ko/...), and updates data/hij_cards.json.
"""

import hashlib
import json
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_FILE = BASE_DIR / "data" / "hij_cards.json"
sys.path.insert(0, str(BASE_DIR / "scripts"))

import upload_to_r2 as r2mod

IMG_PREFIX = "https://pokemoncard.co.kr/public-assets/home/data/cards.image_www/data/"

EN_TO_KO_SETS: Dict[str, List[str]] = {
    "sv5": ["SV5K", "SV5M", "SVHK", "SVHM", "SVP"],
    "sv6": ["SV6", "SV5a", "SVP"],
    "sv6pt5": ["SV6a", "SVP"],
    "sv7": ["SV7", "SVLN", "SVLS", "SVP"],
    "sv8": ["SV8", "SV7a", "SVP"],
    "sv8pt5": ["SV8a", "SVM", "SVP"],
    "sv9": ["SV9", "SVP"],
    "sv10": ["SV10", "SV9a", "SVOD", "SVOM", "SVP"],
    "zsv10pt5": ["SV11B", "SVP"],
    "rsv10pt5": ["SV11W", "SVP"],
    "me1": ["M1L", "M1S", "MBG", "MBD", "MP"],
    "me2": ["M2", "MP"],
    "me2pt5": ["M2a", "MC", "MP"],
    "me3": ["M3", "MP"],
    "me4": ["M4", "MP"],
    "me5": ["M5", "MP"],
    "me55": ["M6", "M6a", "MA", "MC", "MP"],
    "me6": ["M6", "M6a", "MP"],
    "svp": ["SVP", "SV8a", "MC", "M2a", "SVM"],
}

HIJ_VALID_PREFIXES = (
    "SV5", "SV6", "SV7", "SV8", "SV9", "SV10", "SV11", "SVH", "SVL", "SVM", "SVO", "SVP",
    "M1", "M2", "M3", "M4", "M5", "M6", "MA", "MB", "MC", "MP",
)


def search_ko_cards(keyword: str) -> List[dict]:
    boundary = "----WebKitFormBoundaryPTCG"
    fields = {
        "action": "search_text_cards",
        "search_text": keyword,
        "search_params": "cardname",
        "limit": "0",
    }
    body = "".join(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"
        for k, v in fields.items()
    ) + f"--{boundary}--\r\n"
    req = urllib.request.Request(
        "https://pokemoncard.co.kr/v2/ajax2_dev2",
        data=body.encode("utf-8"),
        headers={
            "User-Agent": "Mozilla/5.0",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": "https://pokemoncard.co.kr/cards",
        },
    )
    for attempt in range(2):
        try:
            raw = urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "ignore")
            obj = json.loads(raw)
            r = obj.get("result")
            return list(r.values()) if isinstance(r, dict) else (r or [])
        except Exception:
            time.sleep(0.3 * (attempt + 1))
    return []


def extract_set_code(feat_img: str) -> str:
    # e.g. wmimages/MEGA/M2a/M2a_011.png?w=400 -> M2a
    m = re.search(r"/([A-Za-z0-9]+)/[A-Za-z0-9]+_", feat_img)
    return m.group(1) if m else ""


def pick_best_ko_image(card: dict, results: List[dict]) -> Optional[dict]:
    if not results:
        return None
    set_id = card.get("set_id", "")
    preferred_sets = EN_TO_KO_SETS.get(set_id, [])

    # 1. Exact Korean set match (strictest, guarantees exact HP/attacks match!)
    for pref in preferred_sets:
        for it in results:
            sc = extract_set_code(it.get("feature_image", ""))
            if sc.lower() == pref.lower():
                return it

    # 2. For Trainers and Energies (identical rules across prints), any H/I/J Korean print is 100% valid!
    if card["category"] in ("trainer", "energy"):
        for it in results:
            sc = extract_set_code(it.get("feature_image", "")).upper()
            if sc.startswith(HIJ_VALID_PREFIXES):
                return it
        return results[0]

    # 3. For Pokémon: only accept if there is a single unique H/I/J print in results (avoid wrong-HP mismatch!)
    hij_items = [
        it for it in results
        if extract_set_code(it.get("feature_image", "")).upper().startswith(HIJ_VALID_PREFIXES)
    ]
    if len(hij_items) == 1:
        return hij_items[0]
    # Also if multiple prints are all from the SAME set (e.g. regular + AR/SAR of same card!)
    hij_sets = {extract_set_code(it.get("feature_image", "")).upper() for it in hij_items}
    if len(hij_sets) == 1 and hij_items:
        return hij_items[0]

    return None


def main() -> None:
    env = r2mod.load_env()
    pub_base = env["R2_PUBLIC_URL"].rstrip("/")

    with open(DATA_FILE, encoding="utf-8") as f:
        cards = json.load(f)

    targets = [c for c in cards.values() if "/cards/en/" in (c.get("image_ko") or "")]
    unique_names = sorted({c["name"] for c in targets})
    print(f"Searching pokemoncard.co.kr for {len(unique_names)} unique Korean card names ({len(targets)} cards)...", flush=True)

    search_cache: Dict[str, List[dict]] = {}
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = {ex.submit(search_ko_cards, name): name for name in unique_names}
        for idx, fut in enumerate(as_completed(futs), 1):
            name = futs[fut]
            search_cache[name] = fut.result()
            if idx % 50 == 0 or idx == len(unique_names):
                print(f"  Searched {idx}/{len(unique_names)} names", flush=True)

    # Match each target card to official Korean image URL
    to_upload: Dict[str, str] = {}  # ko_src_url -> r2_url
    card_to_ko_src: Dict[str, str] = {}
    for c in targets:
        res = search_cache.get(c["name"], [])
        best = pick_best_ko_image(c, res)
        if best and best.get("feature_image"):
            feat = best["feature_image"].lstrip("/")
            # pokemoncard.co.kr serves .webp for most cards even when search API returns .png
            feat = re.sub(r"\.png(\?|$)", r".webp\1", feat, flags=re.I)
            full_url = IMG_PREFIX + feat
            card_to_ko_src[c["id"]] = full_url
            to_upload[full_url] = ""

    print(f"Matched {len(card_to_ko_src)}/{len(targets)} cards ({len(to_upload)} unique Korean images)!", flush=True)

    # Download and upload matched Korean images to R2
    uploaded_bytes = 0
    ok_cnt = 0

    def upload_one(src_url: str):
        dl = r2mod.download_image(src_url)
        if not dl:
            return src_url, None, 0
        data, resolved = dl
        ext, mime = r2mod.detect_ext_and_mime(data, resolved)
        digest = hashlib.sha1(src_url.encode("utf-8")).hexdigest()[:14]
        key = f"cards/ko/{digest}.{ext}"
        r2mod.r2_put(env, key, data, mime)
        return src_url, f"{pub_base}/{key}", len(data)

    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = [ex.submit(upload_one, u) for u in to_upload.keys()]
        for fut in as_completed(futs):
            src_url, r2_url, sz = fut.result()
            if r2_url:
                to_upload[src_url] = r2_url
                uploaded_bytes += sz
                ok_cnt += 1

    updated_cards = 0
    for cid, src_url in card_to_ko_src.items():
        r2_url = to_upload.get(src_url)
        if r2_url:
            cards[cid]["image_ko"] = r2_url
            cards[cid]["image_ko_large"] = r2_url
            updated_cards += 1

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(cards, f, ensure_ascii=False)

    rem_en = sum(1 for c in cards.values() if "/cards/en/" in (c.get("image_ko") or ""))
    print(
        f"DONE! Uploaded {ok_cnt} official Korean images ({uploaded_bytes / (1024*1024):.1f} MB) to R2. "
        f"Updated {updated_cards} cards. Remaining English-only cards: {rem_en}/{len(cards)}.",
        flush=True,
    )


if __name__ == "__main__":
    main()
