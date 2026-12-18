import json
import unittest.mock as mock
from pathlib import Path

import pytest
import responses
from PIL import Image

from src.supabase_uploader import (
    MAX_PNG_BYTES,
    SupabaseManifestEntry,
    load_manifest_files,
    optimize_png_under_limit,
    upload_cards_to_supabase,
    write_manifest_file,
)


def _create_sample_png(path: Path, size: tuple[int, int] = (120, 120)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, color=(20, 140, 200, 255)).save(path, format="PNG")
    return path


def test_write_and_load_manifest_skips_video_templates_and_duplicates(tmp_path: Path) -> None:
    entries = [
        SupabaseManifestEntry(
            edition="2027",
            asset_kind="speaker_card",
            source_ref="sess-1",
            variant="cutout",
            file_path="output/sessions/talk.png",
        ),
        SupabaseManifestEntry(
            edition="2027",
            asset_kind="speaker_card",
            source_ref="sess-1",
            variant="cutout",
            file_path="output/sessions/talk.png",
        ),
        SupabaseManifestEntry(
            edition="2027",
            asset_kind="speaker_card",
            source_ref="sess-video",
            variant="cutout",
            file_path="output/video-templates/16-06-2026-host.png",
        ),
    ]
    manifest_path = tmp_path / "speakers-manifest.json"
    write_manifest_file(manifest_path, entries)

    # Bad manifest files should be skipped cleanly without aborting
    (tmp_path / "broken-manifest.json").write_text("{not-json", encoding="utf-8")
    (tmp_path / "not-list-manifest.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    (tmp_path / "mixed-manifest.json").write_text(json.dumps(["skip-me"]), encoding="utf-8")

    loaded = load_manifest_files(tmp_path)
    assert loaded == [entries[0]]


def test_optimize_png_under_limit_compresses_and_skips_if_still_oversized(tmp_path: Path) -> None:
    small_png = _create_sample_png(tmp_path / "small.png")
    small_bytes = optimize_png_under_limit(small_png)
    assert small_bytes is not None
    assert len(small_bytes) <= MAX_PNG_BYTES

    # Force optimization branch and verify tiny limit skips cleanly
    oversized_bytes = optimize_png_under_limit(small_png, max_bytes=10)
    assert oversized_bytes is None

    # Realistic RGBA image that shrinks under a moderate budget after optimization/quantization
    noisy_png = tmp_path / "noisy.png"
    img = Image.effect_noise((600, 600), 100).convert("RGBA")
    img.save(noisy_png, format="PNG")
    raw_len = noisy_png.stat().st_size
    shrunk = optimize_png_under_limit(noisy_png, max_bytes=raw_len - 1)
    assert shrunk is not None
    assert len(shrunk) <= raw_len - 1


def test_upload_cards_retries_5xx_puts_signed_url_and_counts_skipped(tmp_path: Path) -> None:
    output_dir = tmp_path / "output"
    speaker_png = _create_sample_png(output_dir / "sessions" / "talk-1.png")
    sponsor_png = _create_sample_png(output_dir / "sponsor-2027_acme.png")

    entries = [
        SupabaseManifestEntry(
            edition="2027",
            asset_kind="speaker_card",
            source_ref="sess-1",
            variant="cutout",
            file_path=str(speaker_png),
        ),
        SupabaseManifestEntry(
            edition="2027",
            asset_kind="sponsor_card",
            source_ref="sp-1",
            variant="sponsor",
            file_path=str(sponsor_png),
        ),
        SupabaseManifestEntry(
            edition="2027",
            asset_kind="sponsor_card",
            source_ref="sp-missing",
            variant="sponsor",
            file_path="sponsors/missing.png",
        ),
        SupabaseManifestEntry(
            edition="2027",
            asset_kind="sponsor_card",
            source_ref="",
            variant="sponsor",
            file_path=str(sponsor_png),
        ),
    ]

    register_url = "https://www.devbcn.com/api/cron/social-planner/assets/register"
    signed_url = "https://storage.supabase.test/upload/sess-1-cutout.png?token=abc"

    with responses.RequestsMock() as rsps:
        rsps.add(responses.POST, register_url, status=503, body="Temporary outage")
        rsps.add(
            responses.POST,
            register_url,
            status=200,
            json={
                "registered": [
                    {
                        "sourceRef": "sess-1",
                        "variant": "cutout",
                        "signedUrl": signed_url,
                    }
                ],
                "skipped": [
                    {
                        "sourceRef": "sp-1",
                        "variant": "sponsor",
                        "reason": "Already announced and expired",
                    }
                ],
            },
        )
        rsps.add(responses.PUT, signed_url, status=200, body="")

        summary = upload_cards_to_supabase(
            entries,
            api_base_url="https://www.devbcn.com",
            api_auth_token="api-secret",
            output_dir=output_dir,
            backoff_seconds=(0.0, 0.0, 0.0),
        )

        assert summary == {"uploaded": 1, "skipped": 3, "failed": 0}
        assert rsps.calls[1].request.headers["Authorization"] == "Bearer api-secret"
        assert rsps.calls[2].request.headers["Content-Type"] == "image/png"


def test_upload_cards_fails_fast_on_4xx_and_requires_token(tmp_path: Path) -> None:
    output_dir = tmp_path / "output"
    png_path = _create_sample_png(output_dir / "sessions" / "talk.png")
    entries = [
        SupabaseManifestEntry(
            edition="2027",
            asset_kind="speaker_card",
            source_ref="sess-4xx",
            variant="cutout",
            file_path=str(png_path),
        )
    ]

    with pytest.raises(ValueError, match="API_AUTH_TOKEN"):
        upload_cards_to_supabase(
            entries,
            api_base_url="https://www.devbcn.com",
            api_auth_token="",
            output_dir=output_dir,
            backoff_seconds=(0.0, 0.0, 0.0),
        )

    register_url = "https://www.devbcn.com/api/cron/social-planner/assets/register"
    with responses.RequestsMock() as rsps:
        rsps.add(responses.POST, register_url, status=401, json={"error": "Unauthorized"})
        with pytest.raises(Exception):
            upload_cards_to_supabase(
                entries,
                api_base_url="https://www.devbcn.com",
                api_auth_token="bad-token",
                output_dir=output_dir,
                backoff_seconds=(0.0, 0.0, 0.0),
            )
        assert len(rsps.calls) == 1


def test_upload_cards_handles_signed_put_failure_and_missing_prepared(tmp_path: Path) -> None:
    output_dir = tmp_path / "output"
    empty_summary = upload_cards_to_supabase(
        [],
        api_base_url="https://www.devbcn.com",
        api_auth_token="tok",
        output_dir=output_dir,
    )
    assert empty_summary == {"uploaded": 0, "skipped": 0, "failed": 0}

    _create_sample_png(output_dir / "sessions" / "talk-fail.png")
    entries = [
        SupabaseManifestEntry(
            edition="2027",
            asset_kind="speaker_card",
            source_ref="sess-fail",
            variant="cutout",
            file_path="output/sessions/talk-fail.png",
        )
    ]
    register_url = "https://www.devbcn.com/api/cron/social-planner/assets/register"
    signed_url = "https://storage.supabase.test/upload/fail.png"

    with responses.RequestsMock() as rsps:
        rsps.add(
            responses.POST,
            register_url,
            status=200,
            json={
                "registered": [
                    {"sourceRef": "sess-fail", "variant": "cutout", "signedUrl": signed_url},
                    {"sourceRef": "unknown", "variant": "cutout", "signedUrl": ""},
                ],
                "skipped": [],
            },
        )
        rsps.add(responses.PUT, signed_url, status=500, body="boom")

        with mock.patch("src.supabase_uploader.time.sleep"):
            summary = upload_cards_to_supabase(
                entries,
                api_base_url="https://www.devbcn.com",
                api_auth_token="tok",
                output_dir=output_dir,
                backoff_seconds=(0.0,),
            )

        assert summary == {"uploaded": 0, "skipped": 0, "failed": 2}


def test_main_upload_supabase_cli(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("API_AUTH_TOKEN", "api-tok")
    monkeypatch.setenv("DEVBCN_API_BASE_URL", "https://staging.devbcn.com")
    monkeypatch.setenv("SESSIONIZE_API_SLUG", "slug")
    monkeypatch.setattr("sys.argv", ["src/generate_cards.py", "--sponsors", "--upload-supabase"])

    import src.generate_cards
    from src.models import Sponsor

    monkeypatch.setattr(src.generate_cards, "load_dotenv", lambda: None)

    fake_sponsor = Sponsor(
        id="sp-uuid-1",
        name="Acme",
        category="Premium Sponsor",
        logo_url="https://example.com/acme.png",
    )
    with (
        mock.patch("src.generate_cards.fetch_sponsors", return_value=[fake_sponsor]),
        mock.patch(
            "src.generate_cards.composite_sponsor_card",
            return_value=Image.new("RGB", (64, 64)),
        ),
        mock.patch(
            "src.generate_cards.upload_cards_to_supabase",
            return_value={"uploaded": 1, "skipped": 0, "failed": 0},
        ) as upload_mock,
    ):
        src.generate_cards.main()

    assert (tmp_path / "output" / "sponsors-manifest.json").is_file()
    upload_mock.assert_called_once()
    call_kwargs = upload_mock.call_args.kwargs
    assert call_kwargs["api_base_url"] == "https://staging.devbcn.com"
    assert call_kwargs["api_auth_token"] == "api-tok"
