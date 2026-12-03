#!/usr/bin/env python3
"""
Downloads all unique card images referenced in data/hij_cards.json,
uploads them to Cloudflare R2 with immutable CDN cache headers,
enforces a strict 2 GB safety cap (well below R2's 10 GB free tier),
and rewrites data/hij_cards.json to serve images from R2 Public URL.
"""

import datetime
import hashlib
import hmac
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env.r2"
DATA_FILE = BASE_DIR / "data" / "hij_cards.json"
WORK_DIR = BASE_DIR / "tmp_card_images"
MANIFEST_FILE = WORK_DIR / "r2_manifest.json"

MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024  # Hard safety cap: 2 GB (R2 free tier is 10 GB)
MAX_WORKERS = 24


def load_env() -> Dict[str, str]:
    env: Dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def r2_put(env: Dict[str, str], key: str, body: bytes, content_type: str) -> int:
    endpoint = env["R2_ENDPOINT_URL"].rstrip("/")
    bucket = env["R2_BUCKET"]
    access_key = env["R2_ACCESS_KEY_ID"]
    secret_key = env["R2_SECRET_ACCESS_KEY"]

    parsed = urllib.parse.urlparse(endpoint)
    host = parsed.netloc
    base_path = parsed.path.rstrip("/")
    if base_path.endswith("/" + bucket):
        canonical_uri = f"{base_path}/{key}"
    else:
        canonical_uri = f"{base_path}/{bucket}/{key}"
    url = f"{parsed.scheme}://{host}{canonical_uri}"

    now = datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    region = "auto"
    service = "s3"

    payload_hash = hashlib.sha256(body).hexdigest()
    canonical_headers = (
        f"host:{host}\n"
        f"x-amz-content-sha256:{payload_hash}\n"
        f"x-amz-date:{amz_date}\n"
    )
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = f"PUT\n{canonical_uri}\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
        + hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
    )

    def sign(k: bytes, msg: str) -> bytes:
        return hmac.new(k, msg.encode("utf-8"), hashlib.sha256).digest()

    k_date = sign(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = sign(k_date, region)
    k_service = sign(k_region, service)
    k_signing = sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    req = urllib.request.Request(
        url,
        data=body,
        method="PUT",
        headers={
            "Host": host,
            "Content-Type": content_type,
            "Cache-Control": "public, max-age=31536000, immutable",
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            "Authorization": auth_header,
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def detect_ext_and_mime(data: bytes, fallback_url: str) -> Tuple[str, str]:
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    if data.startswith(b"\x89PNG"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    low = fallback_url.lower()
    if ".webp" in low:
        return "webp", "image/webp"
    if ".png" in low:
        return "png", "image/png"
    return "jpg", "image/jpeg"


def candidate_urls(url: str) -> List[str]:
    cands = [url]
    if "wmimages/" in url:
        if re.search(r"\.webp(\?|$)", url, re.I):
            cands.append(re.sub(r"\.webp(\?|$)", r".png\1", url, flags=re.I))
            cands.append(re.sub(r"\.webp(\?|$)", r".jpg\1", url, flags=re.I))
            cands.append(re.sub(r"\.webp(\?|$)", r".jpeg\1", url, flags=re.I))
        elif re.search(r"\.png(\?|$)", url, re.I):
            cands.append(re.sub(r"\.png(\?|$)", r".jpg\1", url, flags=re.I))
    return cands


def download_image(url: str) -> Optional[Tuple[bytes, str]]:
    for cand in candidate_urls(url):
        for attempt in range(2):
            try:
                req = urllib.request.Request(
                    cand,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                        "Accept": "image/webp,image/png,image/jpeg,image/*,*/*;q=0.8",
                    },
                )
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = r.read()
                    if len(data) > 500:
                        return data, cand
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    break  # Try next extension candidate immediately
                time.sleep(0.3 * (attempt + 1))
            except Exception:
                time.sleep(0.3 * (attempt + 1))
    return None


def main() -> None:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    env = load_env()
    pub_base = env["R2_PUBLIC_URL"].rstrip("/")

    with open(DATA_FILE, encoding="utf-8") as f:
        cards = json.load(f)

    manifest: Dict[str, dict] = {}
    if MANIFEST_FILE.exists():
        try:
            manifest = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    # Collect unique (url -> folder) tasks
    tasks: Dict[str, str] = {}
    for c in cards.values():
        ko_u = c.get("image_ko_large") or c.get("image_ko") or ""
        en_u = c.get("image_en") or ""
        if ko_u and not ko_u.startswith(pub_base):
            tasks[ko_u] = "ko" if "pokemoncard.co.kr" in ko_u else "en"
        if en_u and not en_u.startswith(pub_base) and en_u not in tasks:
            tasks[en_u] = "en"

    pending = [(u, folder) for u, folder in tasks.items() if u not in manifest]
    total_bytes = sum(v.get("bytes", 0) for v in manifest.values())
    print(f"Total unique URLs: {len(tasks)}, Already uploaded: {len(manifest)}, Pending: {len(pending)}, Existing size: {total_bytes / (1024*1024):.1f} MB", flush=True)

    lock = threading.Lock()
    stop_flag = threading.Event()
    ok_cnt = 0
    fail_cnt = 0
    t0 = time.time()

    def process_one(url: str, folder: str) -> Tuple[str, bool, int]:
        if stop_flag.is_set():
            return url, False, 0
        res = download_image(url)
        if not res:
            return url, False, 0
        data, resolved_url = res
        ext, mime = detect_ext_and_mime(data, resolved_url)
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:14]
        key = f"cards/{folder}/{digest}.{ext}"

        with lock:
            nonlocal total_bytes
            if total_bytes + len(data) > MAX_TOTAL_BYTES:
                stop_flag.set()
                return url, False, 0

        for attempt in range(3):
            try:
                r2_put(env, key, data, mime)
                r2_url = f"{pub_base}/{key}"
                with lock:
                    total_bytes += len(data)
                    manifest[url] = {"r2_url": r2_url, "bytes": len(data), "key": key}
                return url, True, len(data)
            except Exception:
                time.sleep(0.5 * (attempt + 1))
        return url, False, 0

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futs = [ex.submit(process_one, u, folder) for u, folder in pending]
        for idx, fut in enumerate(as_completed(futs), 1):
            url, ok, sz = fut.result()
            if ok:
                ok_cnt += 1
            else:
                fail_cnt += 1
            if idx % 200 == 0 or idx == len(futs):
                with lock:
                    MANIFEST_FILE.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
                elapsed = time.time() - t0
                print(
                    f"[{idx}/{len(futs)}] ok={ok_cnt} fail={fail_cnt} "
                    f"total_size={total_bytes / (1024*1024):.1f} MB elapsed={elapsed:.1f}s",
                    flush=True,
                )
            if stop_flag.is_set():
                print("SAFETY CAP REACHED (2 GB)! Stopping uploads.", flush=True)
                break

    MANIFEST_FILE.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    # Rewrite hij_cards.json with R2 URLs!
    updated_ko = 0
    updated_en = 0
    for c in cards.values():
        ko_src = c.get("image_ko_large") or c.get("image_ko") or ""
        if ko_src in manifest:
            r2_ko = manifest[ko_src]["r2_url"]
            c["image_ko"] = r2_ko
            c["image_ko_large"] = r2_ko
            updated_ko += 1

        en_src = c.get("image_en") or ""
        if en_src in manifest:
            r2_en = manifest[en_src]["r2_url"]
            c["image_en"] = r2_en
            c["image_en_large"] = r2_en
            c["image"] = r2_en
            c["image_large"] = r2_en
            updated_en += 1

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(cards, f, ensure_ascii=False)

    print(
        f"DONE! Uploaded {ok_cnt} new images (failed={fail_cnt}). "
        f"Total R2 storage used: {total_bytes / (1024*1024):.1f} MB ({total_bytes / (1024*1024*1024):.3f} GB / 10 GB free). "
        f"Updated hij_cards.json: ko={updated_ko}, en={updated_en}.",
        flush=True,
    )


if __name__ == "__main__":
    main()
