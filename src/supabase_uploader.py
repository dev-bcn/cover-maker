import io
import json
import logging
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import requests
from PIL import Image

logger = logging.getLogger(__name__)

MAX_PNG_BYTES = 2_000_000
REGISTER_BATCH_SIZE = 100
DEFAULT_BACKOFF_SECONDS: tuple[float, ...] = (1.0, 2.0, 4.0)
AssetKind = Literal["speaker_card", "sponsor_card"]
AssetVariant = Literal["cutout", "circle", "sponsor"]


@dataclass(frozen=True)
class SupabaseManifestEntry:
    edition: str
    asset_kind: AssetKind
    source_ref: str
    variant: AssetVariant
    file_path: str


def write_manifest_file(manifest_path: Path, entries: list[SupabaseManifestEntry]) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    payload = [asdict(entry) for entry in entries]
    manifest_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_manifest_files(output_dir: Path) -> list[SupabaseManifestEntry]:
    entries: list[SupabaseManifestEntry] = []
    seen_keys: set[tuple[str, str, str, str]] = set()

    for manifest_path in sorted(output_dir.glob("*-manifest.json")):
        try:
            raw_items = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Skipping unreadable manifest file: %s", manifest_path)
            continue

        if not isinstance(raw_items, list):
            logger.warning("Skipping non-list manifest file: %s", manifest_path)
            continue

        for item in raw_items:
            if not isinstance(item, dict):
                continue
            file_path = str(item.get("file_path", ""))
            if "video-templates" in Path(file_path).parts:
                continue

            entry = SupabaseManifestEntry(
                edition=str(item["edition"]),
                asset_kind=item["asset_kind"],
                source_ref=str(item["source_ref"]),
                variant=item["variant"],
                file_path=file_path,
            )
            key = (entry.edition, entry.asset_kind, entry.source_ref, entry.variant)
            if key not in seen_keys:
                seen_keys.add(key)
                entries.append(entry)

    return entries


def _encode_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True, compress_level=9)
    return buffer.getvalue()


def optimize_png_under_limit(image_path: Path, max_bytes: int = MAX_PNG_BYTES) -> bytes | None:
    raw_bytes = image_path.read_bytes()
    if len(raw_bytes) <= max_bytes:
        return raw_bytes

    with Image.open(io.BytesIO(raw_bytes)) as opened:
        optimized = _encode_png(opened)
        if len(optimized) <= max_bytes:
            return optimized

        resized = opened.copy()
        resized.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
        resized_bytes = _encode_png(resized)
        if len(resized_bytes) <= max_bytes:
            return resized_bytes

        quantized = resized.convert("RGBA").quantize(colors=256, method=Image.Quantize.FASTOCTREE)
        quantized_bytes = _encode_png(quantized)
        if len(quantized_bytes) <= max_bytes:
            return quantized_bytes

    logger.warning(
        "Skipping %s: PNG remains above %d bytes after optimization",
        image_path.name,
        max_bytes,
    )
    return None


def _request_with_retry(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict[str, object] | None = None,
    data: bytes | None = None,
    backoff_seconds: tuple[float, ...] = DEFAULT_BACKOFF_SECONDS,
) -> requests.Response:
    max_attempts = len(backoff_seconds) + 1

    for attempt in range(1, max_attempts + 1):
        try:
            response = requests.request(
                method,
                url,
                headers=headers,
                json=json_body,
                data=data,
                timeout=30,
            )
        except requests.RequestException as exc:
            if attempt >= max_attempts:
                raise exc
            time.sleep(backoff_seconds[attempt - 1])
            continue

        if 400 <= response.status_code < 500:
            response.raise_for_status()

        if response.status_code >= 500:
            if attempt >= max_attempts:
                response.raise_for_status()
            time.sleep(backoff_seconds[attempt - 1])
            continue

        return response

    raise RuntimeError("Unexpected retry loop termination")


def _resolve_card_path(output_dir: Path, entry: SupabaseManifestEntry) -> Path:
    candidate = Path(entry.file_path)
    if candidate.is_absolute():
        return candidate
    if candidate.parts and candidate.parts[0] == output_dir.name:
        return output_dir.parent / candidate
    return output_dir / candidate


def _prepare_upload_batch(
    entries: list[SupabaseManifestEntry],
    output_dir: Path,
) -> tuple[list[tuple[SupabaseManifestEntry, bytes]], int]:
    prepared: list[tuple[SupabaseManifestEntry, bytes]] = []
    skipped = 0

    for entry in entries:
        if not entry.source_ref:
            skipped += 1
            continue

        card_path = _resolve_card_path(output_dir, entry)
        if not card_path.is_file():
            logger.warning("Skipping missing card PNG: %s", card_path)
            skipped += 1
            continue

        png_bytes = optimize_png_under_limit(card_path)
        if png_bytes is None:
            skipped += 1
            continue

        prepared.append((entry, png_bytes))

    return prepared, skipped


def upload_cards_to_supabase(
    entries: list[SupabaseManifestEntry],
    *,
    api_base_url: str,
    api_auth_token: str,
    output_dir: Path,
    backoff_seconds: tuple[float, ...] = DEFAULT_BACKOFF_SECONDS,
) -> dict[str, int]:
    if not api_auth_token:
        raise ValueError("API_AUTH_TOKEN is required for Supabase asset uploads")

    prepared, skipped = _prepare_upload_batch(entries, output_dir)
    if not prepared:
        return {"uploaded": 0, "skipped": skipped, "failed": 0}

    register_url = f"{api_base_url.rstrip('/')}/api/cron/social-planner/assets/register"
    auth_headers = {"Authorization": f"Bearer {api_auth_token}"}
    uploaded = 0
    failed = 0

    for start in range(0, len(prepared), REGISTER_BATCH_SIZE):
        chunk = prepared[start : start + REGISTER_BATCH_SIZE]
        bytes_by_key = {(entry.source_ref, entry.variant): data for entry, data in chunk}
        manifest_payload = {
            "items": [
                {
                    "edition": entry.edition,
                    "assetKind": entry.asset_kind,
                    "sourceRef": entry.source_ref,
                    "variant": entry.variant,
                    "contentType": "image/png",
                }
                for entry, _ in chunk
            ]
        }

        response = _request_with_retry(
            "POST",
            register_url,
            headers=auth_headers,
            json_body=manifest_payload,
            backoff_seconds=backoff_seconds,
        )
        body = response.json()
        skipped += len(body.get("skipped", []))

        for item in body.get("registered", []):
            key = (str(item.get("sourceRef", "")), str(item.get("variant", "")))
            png_bytes = bytes_by_key.get(key)
            signed_url = item.get("signedUrl")
            if png_bytes is None or not signed_url:
                failed += 1
                continue

            try:
                _request_with_retry(
                    "PUT",
                    signed_url,
                    headers={"Content-Type": "image/png"},
                    data=png_bytes,
                    backoff_seconds=backoff_seconds,
                )
                uploaded += 1
            except requests.RequestException:
                logger.error(
                    "Failed uploading card %s (%s) to signed URL",
                    key[0],
                    key[1],
                    exc_info=True,
                )
                failed += 1

    return {"uploaded": uploaded, "skipped": skipped, "failed": failed}
