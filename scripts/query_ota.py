#!/usr/bin/env python3
"""Query official Oplus (OPPO / OnePlus / realme) update/v3 OTA servers.

Implements the encrypted ``update/v3`` query protocol modeled on
``RemuruSama/OTA-Pulse`` v6.1.0 (Apache-2.0 license,
https://github.com/RemuruSama/OTA-Pulse) so ``oplus-ota-extractor`` can
discover permanent ``downloadCheck`` / manual full-OTA URLs directly from a
model code and region without copying links manually.

Wire Protocol Overview
----------------------
1. Endpoint selection (per regional server key: ``GL``, ``CN``, ``IN``, ``EU``):
   Each region uses a distinct ``https://component-otapc-*.allawnos.com/update/v3``
   endpoint (``allawntech.com`` for CN), an RSA-2048 X.509 DER public key, and a
   numeric ``negotiationVersion``.
2. Request encryption:
   - Generate a fresh random 256-bit AES key and 16-byte IV.
   - Encrypt the compact UTF-8 JSON body with ``AES/CTR/NoPadding``.
   - Base64-encode the raw AES key, then encrypt *that Base64 string* using
     ``RSA/ECB/OAEPWithSHA-1AndMGF1Padding`` with the regional server's public key.
   - Send the RSA-encrypted key in the ``protectedKey`` HTTP header under
     ``{"SCENE_1": {"protectedKey": ..., "version": "<ms+86400s>", "negotiationVersion": ...}}``.
   - Send the HTTP POST body as ``{"params": "{\"cipher\":\"...\",\"iv\":\"...\"}"}``.
3. Response decryption:
   - HTTP 200 outer JSON carries ``responseCode`` (``200`` = ok, ``2004`` = no update,
     ``2423`` = Early Access / taste quota reached) and an encrypted JSON string
     under ``body`` containing ``{"cipher": "...", "iv": "..."}``.
   - Decrypt with the same per-request AES-256 key and the *response* IV.
4. Critical Oplus query quirks (matching OTA-Pulse v6.1.0):
   - **NV carrier encoding:** ``nvCarrier`` header takes the 8-bit binary form of
     the hex NV identifier (e.g. ``NV1B`` -> ``00011011``, ``NV44`` -> ``01000100``).
   - **Embedded NV prefix in ``otaVersion``:** Many regional builds (notably India
     ``RMX3842IN`` and ``CPH2721IN``) return ``2004`` unless ``NVxx`` is inserted
     directly before ``_11.`` (``RMX3842NV1B_11.F.01_0001_100001010000``).
     Auto-scanning queries both the NV-prefixed and bare forms.
   - **Sentinel timestamp ``100001010000``:** Requests the latest full OTA above
     an artificially old base timestamp.
   - **``model`` == ``productName``:** Both fields carry the regional product name
     (e.g. ``RMX3842IN``, ``CPH2721IN``, ``RMX3842EEA``).
   - **Request mode matrix:** Newer builds frequently appear only under
     ``server_auto`` (not ``manual``). Auto-scanning checks all four modes:
     ``manual``, ``server_auto``, ``client_auto``, and ``taste``.
   - **ColorOS 17 / Android 17 unification (``rui_version >= 7``):** Sets
     ``isRealme="0"``, ``androidVersion="Android 17"``, and
     ``colorOSVersion="ColorOS 17.0"``.

Security & Persistence Notes
----------------------------
- Uses only Python standard library + ``cryptography`` (no third-party HTTP deps).
- Never logs AES keys, ``protectedKey`` payloads, or expiring resolved CDN URLs.
- Always outputs ``manualUrl`` (the permanent ``downloadCheck`` or
  ``gauss-componentotamanual`` URL) rather than an expiring signed OSS object URL.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

# Default search parameters matching OTA-Pulse v6.1.0 WatchlistScanner / OtaUtils
SENTINEL_BUILD_SUFFIX = "01_0001_100001010000"
DEFAULT_GENERATION_LETTERS: tuple[str, ...] = ("F", "C", "A", "H", "J")
DEFAULT_SCAN_MODES: tuple[str, ...] = ("manual", "server_auto", "client_auto", "taste")
DEFAULT_MAX_WORKERS = 4
DEFAULT_TIMEOUT_SEC = 15
DEFAULT_MAX_RETRIES = 4
RESPONSE_CODE_OK = 200
RESPONSE_CODE_NO_UPDATE = 2004
RESPONSE_CODE_TASTE_LIMIT = 2423

# Regional update/v3 server table from OTA-Pulse Data.kt:
# server_key -> (url, rsa_der_pubkey_b64, negotiation_version, u_region)
SERVERS: dict[str, tuple[str, str, str, str]] = {
    "GL": (
        "https://component-otapc-sg.allawnos.com/update/v3",
        "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAkA980wxi+eTGcFDiw2I6RrUeO4jL/"
        "Aj3Yw4dNuW7tYt+O1sRTHgrzxPD9SrOqzz7G0KgoSfdFHe3JVLPN+U1waK+T0HfLusVJshDaM"
        "rMiQFDUiKajb+QKr+bXQhVofH74fjat+oRJ8vjXARSpFk4/41x5j1Bt/2bHoqtdGPcUizZ4wh"
        "Mwzap+hzVlZgs7BNfepo24PWPRujsN3uopl+8u4HFpQDlQl7GdqDYDj2zNOHdFQI2UpSf0aIe"
        "KCKOpSKF72KDEESpJVQsqO4nxMwEi2jMujQeCHyTCjBZ+W35RzwT9+0pyZv8FB3c7FYY9FdF/"
        "+lvfax5mvFEBd9jO+dpMQIDAQAB",
        "1615895993238",
        "GL",
    ),
    "CN": (
        "https://component-otapc-cn.allawntech.com/update/v3",
        "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEApXYGXQpNL7gmMzzvajHaoZIHQQvBc"
        "2cOEhJc7/tsaO4sT0unoQnwQKfNQCuv7qC1Nu32eCLuewe9LSYhDXr9KSBWjOcCFXVXteLO9WC"
        "aAh5hwnUoP/5/Wz0jJwBA+yqs3AaGLA9wJ0+B2lB1vLE4FZNE7exUfwUc03fJxHG9nCLKjIZl"
        "rnAAHjRCd8mpnADwfkCEIPIGhnwq7pdkbamZcoZfZud1+fPsELviB9u447C6bKnTU4AaMcR9Y"
        "2/uI6TJUTcgyCp+ilgU0JxemrSIPFk3jbCbzamQ6Shkw/jDRzYoXpBRg/2QDkbq+j3ljInu0R"
        "HDfOeXf3VBfHSnQ66HCwIDAQAB",
        "1615879139745",
        "CN",
    ),
    "IN": (
        "https://component-otapc-in.allawnos.com/update/v3",
        "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAwYtghkzeStC9YvAwOQmWylbp74Tj8"
        "hhi3f9IlK7A/CWrGbLgzz/BeKxNb45zBN8pgaaEOwAJ1qZQV5G4nProWCPOP1ro1PkemFJvw/"
        "vzOOT5uN0ADnHDzZkZXCU/knxqUSfLcwQlHXsYhNsAm7uOKjY9YXF4zWzYN0eFPkML3Pj/zg7"
        "hl/ov9clB2VeyI1/blMHFfcNA/fvqDTENXcNBIhgJvXiCpLcZqp+aLZPC5AwY/sCb3j5jTWer"
        "0Rk0ZjQBZE1AncwYvUx4mA65U59cWpTyl4c47J29MsQ66hqWv6eBHlDNZSEsQpHePUqgsf7lm"
        "O5Wd7teB8ugQki2oz1Y5QIDAQAB",
        "1615896309308",
        "IN",
    ),
    "EU": (
        "https://component-otapc-eu.allawnos.com/update/v3",
        "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAh8/EThsK3f0WyyPgrtXb/D0Xni6UZ"
        "NppaQHUqHWo976cybl92VxmehE0ISObnxERaOtrlYmTPIxkVC9MMueDvTwZ1l0KxevZVKU0sJ"
        "RxNR9AFcw6D7k9fPzzpNJmhSlhpNbt3BEepdgibdRZbacF3NWy3ejOYWHgxC+I/Vj1v7QU5gD"
        "+1OhgWeRDcwuV4nGY1ln2lvkRj8EiJYXfkSq/wUI5AvPdNXdEqwou4FBcf6mD84G8pKDyNTQw"
        "wuk9lvFlcq4mRqgYaFg9DAgpDgqVK4NTJWM7tQS1GZuRA6PhupfDqnQExyBFhzCefHkEhcFyw"
        "NyxlPe953NWLFWwbGvFKwIDAQAB",
        "1615897067573",
        "EU",
    ),
}

# Region table from OTA-Pulse RegionData.kt: region -> (nv_id, server_key)
REGIONS: dict[str, tuple[str, str]] = {
    "GLO": ("NVA7", "GL"),
    "GL": ("NVA7", "GL"),
    "CN": ("NV97", "CN"),
    "VN": ("NV3C", "EU"),
    "IN": ("NV1B", "IN"),
    "EU": ("NV44", "EU"),
    "TR": ("NV51", "GL"),
    "RU": ("NV37", "EU"),
    "MEA": ("NVA6", "EU"),
    "SA": ("NV83", "EU"),
    "SG": ("NV2C", "EU"),
    "TH": ("NV39", "EU"),
    "LATAM": ("NV9A", "EU"),
    "BR": ("NV9E", "GL"),
    "TW": ("NV1A", "EU"),
    "MY": ("NV38", "EU"),
    "ID": ("NV33", "EU"),
    "KZ": ("NV5A", "EU"),
    "OCA": ("NVA5", "EU"),
    "PH": ("NV3D", "EU"),
    "LK": ("NV60", "EU"),
}

# Regional product_name suffix convention observed across realme/OPPO/OnePlus models.
# Other regions generally use the bare model code (with explicit --product-name override).
PRODUCT_NAME_SUFFIXES: dict[str, str] = {
    "IN": "IN",
    "EU": "EEA",
    "RU": "RU",
    "TR": "TR",
}

_KNOWN_SUFFIXES = tuple(
    sorted(
        {
            "EEA", "IN", "RU", "TR", "CN", "EU", "TW", "MEA", "SA", "SG",
            "TH", "LATAM", "BR", "MY", "ID", "KZ", "OCA", "VN", "GLO", "PH", "LK",
        },
        key=len,
        reverse=True,
    )
)
_NV_SUFFIX_RE = re.compile(r"NV[0-9A-F]{2}$", re.IGNORECASE)
_TIMESTAMP_RE = re.compile(r"(?:_|\.)(20\d{10})(?:$|[._])")
_BUILD_NUMBER_RE = re.compile(r"[._][A-Za-z]\.(\d+)")
_LETTER_RE = re.compile(r"_11[._]([A-Za-z])\.")
_ANDROID_MAJOR_RE = re.compile(r"(\d+)")
_LETTER_RANK: dict[str, int] = {
    "A": 10, "B": 15, "C": 20, "D": 25, "E": 30,
    "F": 40, "G": 45, "H": 50, "I": 55, "J": 60, "K": 70,
}


def nvid_to_binary(nvid: str, fallback_region: str = "IN") -> str:
    """Convert an Oplus hex NV ID (e.g. ``NV1B``) to an 8-bit binary carrier string.

    Sending literal ``"NV1B"`` in the ``nvCarrier`` header causes HTTP 200 with
    server ``responseCode: 500``. Pass-through is allowed when ``nvid`` is
    already an 8-bit binary string.
    """
    trimmed = (nvid or "").strip().upper()
    if len(trimmed) == 8 and set(trimmed) <= {"0", "1"}:
        return trimmed
    if trimmed.startswith("NV") and len(trimmed) >= 3:
        try:
            return format(int(trimmed[2:], 16), "08b")
        except ValueError:
            pass
    default_by_server = {"CN": "10010111", "EU": "01000100"}
    return default_by_server.get(fallback_region.upper(), "00011011")


def normalize_base_model(raw_model: str) -> str:
    """Strip regional suffixes, ``_11.*`` markers, and trailing ``NVxx`` tags."""
    base = (raw_model or "").strip().split("_11", 1)[0].split(".", 1)[0]
    for suffix in _KNOWN_SUFFIXES:
        if len(base) > len(suffix) and base.upper().endswith(suffix):
            base = base[: -len(suffix)]
            break
    return _NV_SUFFIX_RE.sub("", base).strip().upper()


def infer_product_name(model: str, region: str, override: str = "") -> str:
    """Return the regional ``productName`` (e.g. ``RMX3842`` + ``IN`` -> ``RMX3842IN``).

    If ``override`` is provided, it is returned verbatim (trimmed). Otherwise,
    regions in :data:`PRODUCT_NAME_SUFFIXES` append their standard suffix to the
    normalized base model, while remaining regions use the bare base model.
    """
    if override and override.strip():
        return override.strip()
    base = normalize_base_model(model)
    suffix = PRODUCT_NAME_SUFFIXES.get((region or "").strip().upper(), "")
    return f"{base}{suffix}" if suffix else base


def build_ota_version_candidates(model: str, nvid: str, letters: list[str] | tuple[str, ...]) -> list[str]:
    """Build deduplicated OTA query strings with and without embedded ``NVxx``.

    Example for ``RMX3842``, ``NV1B``, ``["F"]``::

        [
            "RMX3842NV1B_11.F.01_0001_100001010000",
            "RMX3842_11.F.01_0001_100001010000",
        ]
    """
    base = normalize_base_model(model)
    clean_nv = (nvid or "").strip().upper()
    if not (clean_nv.startswith("NV") and len(clean_nv) == 4):
        clean_nv = ""
    out: list[str] = []
    for raw_letter in letters:
        letter = raw_letter.strip().upper()
        if not letter:
            continue
        if clean_nv:
            cand_nv = f"{base}{clean_nv}_11.{letter}.{SENTINEL_BUILD_SUFFIX}"
            if cand_nv not in out:
                out.append(cand_nv)
        cand_bare = f"{base}_11.{letter}.{SENTINEL_BUILD_SUFFIX}"
        if cand_bare not in out:
            out.append(cand_bare)
    return out


def resolve_os_versions(rui_version: int) -> tuple[int, int, str, str, str]:
    """Map ``rui_version`` to ``(android_ver, cos_ver, android_str, cos_str, is_realme_policy)``.

    On ColorOS 17 / Android 17 (``rui_version >= 7`` or ``>= 17``), realme UI and
    OxygenOS merge into unified ColorOS so ``isRealme`` must be ``"0"``.
    """
    if rui_version >= 11:
        android_ver, cos_ver = rui_version, rui_version
    elif rui_version >= 6:
        android_ver, cos_ver = 10 + rui_version, 10 + rui_version
    elif rui_version == 1:
        android_ver, cos_ver = 10, 7
    else:
        android_ver, cos_ver = 10 + rui_version - 1, 11 + rui_version - 2
    android_str = f"Android {android_ver}" if android_ver >= 17 else f"Android{android_ver}.0"
    cos_str = f"ColorOS {cos_ver}.0" if cos_ver >= 17 else f"ColorOS{cos_ver}"
    realme_override = "0" if cos_ver >= 17 else ""
    return android_ver, cos_ver, android_str, cos_str, realme_override


def build_request_components(
    *,
    model_field: str,
    ota_version: str,
    server_key: str,
    nvid: str,
    req_mode: str = "manual",
    rui_version: int = 6,
    gray: int = 0,
    language: str = "",
    device_id_seed: str = "0",
    now_ms: int | None = None,
) -> tuple[dict[str, Any], dict[str, str], str]:
    """Construct unencrypted JSON body, HTTP headers (pre-``protectedKey``), and URL."""
    server_key = server_key.upper()
    if server_key not in SERVERS:
        raise ValueError(f"Unsupported server key: {server_key!r}")
    url, _pub_b64, _neg_ver, u_region = SERVERS[server_key]
    nv_carrier = nvid_to_binary(nvid, fallback_region=server_key)
    ota_prefix = "_".join(ota_version.split("_")[:2])
    ts_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    _aver, _cver, android_str, cos_str, realme_override = resolve_os_versions(rui_version)
    is_realme = realme_override or ("1" if "RMX" in model_field.upper() else "0")
    lang = language.strip() or ("zh-CN" if server_key == "CN" else "en-EN")
    device_id = hashlib.sha256(device_id_seed.encode("utf-8")).hexdigest()
    is_taste = req_mode.lower() == "taste"

    body: dict[str, Any] = {
        "language": lang,
        "romVersion": ota_prefix,
        "otaVersion": ota_version,
        "androidVersion": android_str,
        "colorOSVersion": cos_str,
        "model": model_field,
        "productName": model_field,
        "operator": "unknown",
        "uRegion": u_region,
        "trackRegion": u_region,
        "imei": "000000000000000",
        "imei1": "000000000000000",
        "mode": "0",
        "registrationId": "unknown",
        "deviceId": device_id,
        "version": "3",
        "type": "1",
        "otaPrefix": ota_prefix,
        "isRealme": is_realme,
        "time": str(ts_ms),
        "canCheckSelf": "0",
        "gray": str(gray),
        "reqMode": req_mode,
        "supportDLTaste": "1" if is_taste else "0",
    }
    if is_taste:
        body["canUpgVer"] = "svt"
        body["h5LinkVersion"] = 7

    headers: dict[str, str] = {
        "language": lang,
        "romVersion": ota_prefix,
        "otaVersion": ota_version,
        "androidVersion": android_str,
        "colorOSVersion": cos_str,
        "model": model_field,
        "infVersion": "1",
        "operator": "unknown",
        "nvCarrier": nv_carrier,
        "uRegion": u_region,
        "trackRegion": u_region,
        "imei": "000000000000000",
        "imei1": "000000000000000",
        "deviceId": device_id,
        "mode": req_mode,
        "channel": "pc",
        "version": "2",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "NULL",
    }
    return body, headers, url


def _load_crypto() -> tuple[Any, Any, Any, Any, Any, Any]:
    """Import ``cryptography`` lazily so pure helpers stay importable anywhere."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise RuntimeError(
            "Missing required dependency 'cryptography'. Install with: "
            "python3 -m pip install cryptography  (or apt install python3-cryptography)"
        ) from exc
    return hashes, serialization, padding, Cipher, algorithms, modes


def encrypt_request(
    body: dict[str, Any],
    pub_key_b64: str,
    negotiation_version: str,
    now_ms: int,
    *,
    aes_key: bytes | None = None,
    iv: bytes | None = None,
) -> tuple[dict[str, str], str, bytes]:
    """Encrypt an ``update/v3`` request body and build its ``protectedKey`` header.

    Returns ``(post_payload_dict, protected_key_header_json, aes_key_bytes)``.
    """
    hashes, serialization, padding, Cipher, algorithms, modes = _load_crypto()
    key = aes_key if aes_key is not None else os.urandom(32)
    nonce = iv if iv is not None else os.urandom(16)
    plaintext = json.dumps(body, separators=(",", ":")).encode("utf-8")

    encryptor = Cipher(algorithms.AES(key), modes.CTR(nonce)).encryptor()
    ciphertext = encryptor.update(plaintext) + encryptor.finalize()

    pub_key = serialization.load_der_public_key(base64.b64decode(pub_key_b64))
    aes_key_b64 = base64.b64encode(key).decode("ascii")
    protected_key_b64 = base64.b64encode(
        pub_key.encrypt(
            aes_key_b64.encode("utf-8"),
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA1()),
                algorithm=hashes.SHA1(),
                label=None,
            ),
        )
    ).decode("ascii")

    protected_header = json.dumps(
        {
            "SCENE_1": {
                "protectedKey": protected_key_b64,
                "version": str(int(now_ms) + 86400 * 1000),
                "negotiationVersion": negotiation_version,
            }
        },
        separators=(",", ":"),
    )
    post_payload = {
        "params": json.dumps(
            {
                "cipher": base64.b64encode(ciphertext).decode("ascii"),
                "iv": base64.b64encode(nonce).decode("ascii"),
            },
            separators=(",", ":"),
        )
    }
    return post_payload, protected_header, key


def decrypt_response(enc_body_str: str, aes_key: bytes) -> dict[str, Any]:
    """Decrypt the ``body`` JSON string returned by ``update/v3``."""
    _hashes, _serialization, _padding, Cipher, algorithms, modes = _load_crypto()
    enc_obj = json.loads(enc_body_str)
    cipher_b64 = enc_obj.get("cipher", "")
    iv_b64 = enc_obj.get("iv", "")
    if not cipher_b64 or not iv_b64:
        raise ValueError("Encrypted response missing 'cipher' or 'iv'")
    decryptor = Cipher(
        algorithms.AES(aes_key),
        modes.CTR(base64.b64decode(iv_b64)),
    ).decryptor()
    plain = decryptor.update(base64.b64decode(cipher_b64)) + decryptor.finalize()
    return json.loads(plain.decode("utf-8"))


def _strip_ws(val: Any) -> str:
    return "".join(str(val or "").split())


def parse_components(content: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse decrypted ``update/v3`` JSON into normalized OTA component records."""
    root = content.get("body") if isinstance(content.get("body"), dict) else content
    if root.get("checkFailReason") is not None:
        return []
    components = root.get("components")
    if not isinstance(components, list):
        return []
    results: list[dict[str, Any]] = []
    for comp in components:
        if not isinstance(comp, dict):
            continue
        packets = comp.get("componentPackets") or {}
        if not isinstance(packets, dict):
            continue
        manual_url = _strip_ws(packets.get("manualUrl"))
        alt_url = _strip_ws(packets.get("url"))
        best_url = manual_url or alt_url
        if not best_url:
            continue
        size_raw = packets.get("size", 0)
        try:
            size_bytes = int(size_raw)
        except (TypeError, ValueError):
            size_bytes = 0
        results.append(
            {
                "manual_url": best_url,
                "url": alt_url,
                "ota_version": str(root.get("realOtaVersion") or ""),
                "version_name": str(root.get("realVersionName") or ""),
                "android_version": str(root.get("realAndroidVersion") or ""),
                "os_version": str(root.get("realOsVersion") or ""),
                "security_patch": str(root.get("securityPatch") or ""),
                "size_bytes": size_bytes,
                "md5": str(packets.get("md5") or ""),
            }
        )
    return results


def rank_candidate(cand: dict[str, Any]) -> tuple[int, int, int, int]:
    """Build a sort key preferring newer Android major, timestamp, build, and letter."""
    android_m = _ANDROID_MAJOR_RE.search(str(cand.get("android_version") or ""))
    android_major = int(android_m.group(1)) if android_m else 0
    ota_ver = str(cand.get("ota_version") or "")
    ts_m = _TIMESTAMP_RE.search(ota_ver)
    timestamp = int(ts_m.group(1)) if ts_m else 0
    build_m = _BUILD_NUMBER_RE.search(ota_ver)
    build_num = int(build_m.group(1)) if build_m else 0
    letter_m = _LETTER_RE.search(ota_ver)
    letter_rank = _LETTER_RANK.get(letter_m.group(1).upper(), 0) if letter_m else 0
    return (android_major, timestamp, build_num, letter_rank)


def pick_best_candidate(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the highest-ranked full OTA candidate, or ``None`` if empty."""
    if not candidates:
        return None
    return max(candidates, key=rank_candidate)


def _post_update_v3(
    url: str,
    post_payload: dict[str, str],
    headers: dict[str, str],
    *,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict[str, Any]:
    """POST encrypted payload to Oplus ``update/v3`` with HTTP 429 retry/backoff."""
    raw_body = json.dumps(post_payload, separators=(",", ":")).encode("utf-8")
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, data=raw_body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < max_retries:
                time.sleep(0.8 * attempt + random.uniform(0.0, 0.4))
                continue
            return {"responseCode": exc.code, "errMsg": f"HTTP {exc.code}"}
        except Exception as exc:
            if attempt < max_retries:
                time.sleep(0.5 * attempt)
                continue
            return {"responseCode": -1, "errMsg": str(exc)}
    return {"responseCode": -1, "errMsg": "Exhausted retries"}


def query_single(
    *,
    model_field: str,
    ota_version: str,
    server_key: str,
    nvid: str,
    req_mode: str = "manual",
    rui_version: int = 6,
    gray: int = 0,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any] | None:
    """Execute one encrypted ``update/v3`` query and return the top component or ``None``."""
    now_ms = int(time.time() * 1000)
    body, headers, url = build_request_components(
        model_field=model_field,
        ota_version=ota_version,
        server_key=server_key,
        nvid=nvid,
        req_mode=req_mode,
        rui_version=rui_version,
        gray=gray,
        now_ms=now_ms,
    )
    _url, pub_b64, neg_ver, _u_region = SERVERS[server_key.upper()]
    post_payload, protected_header, aes_key = encrypt_request(body, pub_b64, neg_ver, now_ms)
    headers["protectedKey"] = protected_header

    data = _post_update_v3(url, post_payload, headers, timeout_sec=timeout_sec)
    root_obj = data.get("body") if isinstance(data.get("body"), dict) else data
    rc = root_obj.get("responseCode", RESPONSE_CODE_OK)
    if rc != RESPONSE_CODE_OK:
        return None
    enc_body = data.get("body")
    if not isinstance(enc_body, str) or not enc_body:
        return None
    content = decrypt_response(enc_body, aes_key)
    comps = parse_components(content)
    if not comps:
        return None
    hit = dict(comps[0])
    hit["matched_mode"] = req_mode
    hit["matched_query_ota"] = ota_version
    hit["matched_product_name"] = model_field
    hit["server_key"] = server_key.upper()
    return hit


def _run_matrix(
    *,
    product_name: str,
    base_model: str,
    server_key: str,
    nvid: str,
    letters: list[str],
    modes: list[str],
    rui_version: int,
    gray: int,
    max_workers: int,
    timeout_sec: int,
) -> list[dict[str, Any]]:
    ota_queries = build_ota_version_candidates(base_model, nvid, letters)
    jobs = [
        (product_name, ota_q, server_key, nvid, mode, rui_version, gray, timeout_sec)
        for ota_q in ota_queries
        for mode in modes
    ]
    dedup: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        futs = [
            pool.submit(
                query_single,
                model_field=j[0],
                ota_version=j[1],
                server_key=j[2],
                nvid=j[3],
                req_mode=j[4],
                rui_version=j[5],
                gray=j[6],
                timeout_sec=j[7],
            )
            for j in jobs
        ]
        for fut in as_completed(futs):
            res = fut.result()
            if not res:
                continue
            key = res.get("ota_version") or res.get("manual_url", "")
            if key and key not in dedup:
                dedup[key] = res
    return sorted(dedup.values(), key=rank_candidate, reverse=True)


def _follow_upgrade_chain(
    hits: list[dict[str, Any]],
    *,
    server_key: str,
    nvid: str,
    rui_version: int,
    gray: int,
    timeout_sec: int,
    max_hops: int = 5,
) -> list[dict[str, Any]]:
    """Follow cross-major OTA hops using real returned ``ota_version`` values.

    Some models (e.g. ``CPH2825``) reject fake ``11.C.01`` sentinels with
    ``2004``, yet return ``17.0.0.102`` (``11.C.45``) when queried with the
    real ``11.A.30`` build returned by the initial scan.
    """
    dedup: dict[str, dict[str, Any]] = {}
    seen_queries: set[str] = set()
    queue: list[dict[str, Any]] = []
    for h in hits:
        key = h.get("ota_version") or h.get("manual_url", "")
        if key and key not in dedup:
            dedup[key] = h
            queue.append(h)

    hops = 0
    while queue and hops < max_hops:
        next_queue: list[dict[str, Any]] = []
        for cur in queue:
            cur_ota = str(cur.get("ota_version") or "").strip()
            pname = str(cur.get("matched_product_name") or "").strip()
            if not cur_ota or not pname or cur_ota in seen_queries:
                continue
            seen_queries.add(cur_ota)
            mode = str(cur.get("matched_mode") or "manual")
            try_modes = [mode]
            for alt in ("manual", "server_auto"):
                if alt not in try_modes:
                    try_modes.append(alt)
            hop_rui = max(rui_version, 7) if "17" in str(cur.get("android_version") or "") else rui_version
            found: dict[str, Any] | None = None
            for m in try_modes:
                found = query_single(
                    model_field=pname,
                    ota_version=cur_ota,
                    server_key=server_key,
                    nvid=nvid,
                    req_mode=m,
                    rui_version=hop_rui,
                    gray=gray,
                    timeout_sec=timeout_sec,
                )
                if found:
                    break
            if not found:
                continue
            fkey = found.get("ota_version") or found.get("manual_url", "")
            if fkey and fkey not in dedup:
                dedup[fkey] = found
                next_queue.append(found)
        queue = next_queue
        hops += 1

    return sorted(dedup.values(), key=rank_candidate, reverse=True)


def scan_ota(
    *,
    model: str,
    region: str,
    product_name: str = "",
    ota_group: str = "auto",
    req_mode: str = "auto",
    rui_version: int = 6,
    nv_id: str = "",
    server_override: str = "",
    gray: int = 0,
    max_workers: int = DEFAULT_MAX_WORKERS,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> list[dict[str, Any]]:
    """Scan Oplus ``update/v3`` for a device model & region, newest build first.

    If ``product_name`` is omitted and the inferred regional name (e.g.
    ``RMX3842IN``) returns no hits, falls back automatically to the bare base
    model code (``RMX3842``). Follows real returned ``ota_version`` hops to
    catch cross-major upgrades when fake sentinels return ``2004``.
    """
    region_key = region.strip().upper()
    if region_key not in REGIONS and not (nv_id and server_override):
        raise ValueError(
            f"Unknown region {region!r}. Known: {', '.join(sorted(REGIONS))} "
            "(or pass --nv-id and --server explicitly)."
        )
    default_nv, default_server = REGIONS.get(region_key, ("NV1B", "IN"))
    effective_nv = (nv_id or default_nv).strip().upper()
    effective_server = (server_override or default_server).strip().upper()
    base_model = normalize_base_model(model)
    effective_pname = infer_product_name(base_model, region_key, override=product_name)
    letters = list(DEFAULT_GENERATION_LETTERS) if ota_group.lower() == "auto" else [ota_group.upper()]
    modes = list(DEFAULT_SCAN_MODES) if req_mode.lower() == "auto" else [req_mode.lower()]

    hits = _run_matrix(
        product_name=effective_pname,
        base_model=base_model,
        server_key=effective_server,
        nvid=effective_nv,
        letters=letters,
        modes=modes,
        rui_version=rui_version,
        gray=gray,
        max_workers=max_workers,
        timeout_sec=timeout_sec,
    )
    if not hits and not product_name.strip() and effective_pname != base_model:
        hits = _run_matrix(
            product_name=base_model,
            base_model=base_model,
            server_key=effective_server,
            nvid=effective_nv,
            letters=letters,
            modes=modes,
            rui_version=rui_version,
            gray=gray,
            max_workers=max_workers,
            timeout_sec=timeout_sec,
        )
    if hits:
        hits = _follow_upgrade_chain(
            hits,
            server_key=effective_server,
            nvid=effective_nv,
            rui_version=rui_version,
            gray=gray,
            timeout_sec=timeout_sec,
        )
    return hits


def _write_github_output(best: dict[str, Any]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT", "")
    if not out_path:
        return
    fields = {
        "orig_url": best.get("manual_url", ""),
        "matched_mode": best.get("matched_mode", ""),
        "matched_query_ota": best.get("matched_query_ota", ""),
        "matched_product_name": best.get("matched_product_name", ""),
        "ota_version": best.get("ota_version", ""),
        "version_name": best.get("version_name", ""),
        "android_version": best.get("android_version", ""),
        "security_patch": best.get("security_patch", ""),
        "size_bytes": str(best.get("size_bytes", 0)),
    }
    with Path(out_path).open("a", encoding="utf-8") as fh:
        for k, v in fields.items():
            fh.write(f"{k}={v}\n")


def _human_size(num: int) -> str:
    val = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.2f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{num} B"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Discover permanent Oplus/OPPO/OnePlus/realme OTA URLs via OTA-Pulse update/v3 protocol."
    )
    p.add_argument("--model", required=True, help="Hardware model code (e.g. RMX3842, CPH2721, CPH2801)")
    p.add_argument("--region", default="IN", help="Region code (e.g. IN, SG, EU, GLO, CN, ID, MY, TH, MEA)")
    p.add_argument("--product-name", default="", help="Optional regional productName override (e.g. RMX3842IN)")
    p.add_argument("--ota-group", default="auto", choices=("auto", "A", "C", "F", "H", "J"))
    p.add_argument("--req-mode", default="auto", choices=("auto", "manual", "server_auto", "client_auto", "taste"))
    p.add_argument("--rui-version", type=int, default=6, help="6=Android 15/16 (default), 7=Android 17 / ColorOS 17")
    p.add_argument("--nv-id", default="", help="Optional hex NV ID override (e.g. NV1B)")
    p.add_argument("--server", default="", choices=("", "GL", "CN", "IN", "EU"), help="Optional server override")
    p.add_argument("--gray", type=int, default=0)
    p.add_argument("--workers", type=int, default=DEFAULT_MAX_WORKERS)
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC)
    p.add_argument("--all", action="store_true", help="Print all discovered builds instead of only the newest")
    p.add_argument("--json", action="store_true", help="Emit JSON output")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        hits = scan_ota(
            model=args.model,
            region=args.region,
            product_name=args.product_name,
            ota_group=args.ota_group,
            req_mode=args.req_mode,
            rui_version=args.rui_version,
            nv_id=args.nv_id,
            server_override=args.server,
            gray=args.gray,
            max_workers=args.workers,
            timeout_sec=args.timeout,
        )
    except Exception as exc:
        print(f"ERROR: OTA-Pulse lookup failed: {exc}", file=sys.stderr)
        return 1

    if not hits:
        print(
            f"ERROR: No full OTA found for model={args.model} region={args.region} "
            f"(ota_group={args.ota_group}, req_mode={args.req_mode}).",
            file=sys.stderr,
        )
        return 2

    best = hits[0]
    _write_github_output(best)

    if args.json:
        print(json.dumps(hits if args.all else best, indent=2))
        return 0

    to_show = hits if args.all else [best]
    for item in to_show:
        print(
            f"[{item['matched_mode']} via {item['matched_query_ota']} / {item['matched_product_name']}] "
            f"{item['version_name'] or item['ota_version']} ({item['ota_version']}) | "
            f"{item['android_version']} / {item['os_version']} | patch {item['security_patch']} | "
            f"{_human_size(int(item['size_bytes']))}"
        )
        print(f"  URL: {item['manual_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
