from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig
from plugins.platforms.whatsapp.adapter import WhatsAppAdapter
from tests.gateway.test_whatsapp_formatting import _AsyncCM, _make_adapter


class TestWhatsAppNativeFormatting:

    def test_invisible_unicode_prefixes_are_sanitized(self):
        adapter = _make_adapter()

        assert adapter.format_message("\u2060\u202ftext") == " text"


@pytest.mark.asyncio
@pytest.mark.parametrize("filename,size", [("static.webp", 4718), ("animated.webp", 187248)])
async def test_send_sticker_posts_explicit_native_type(tmp_path, filename, size):
    adapter = _make_adapter()
    sticker = tmp_path / filename
    # Deliberately opaque bytes: only the bridge validates/detects animation.
    sticker.write_bytes(b"x" * size)
    resp = MagicMock(status=200)
    resp.json = AsyncMock(return_value={"success": True, "messageId": "sticker-msg"})
    adapter._http_session.post = MagicMock(return_value=_AsyncCM(resp))

    result = await adapter.send_sticker("15551234567", str(sticker))

    assert result.success
    assert result.message_id == "sticker-msg"
    assert result.raw_response == {"success": True, "messageId": "sticker-msg"}
    call = adapter._http_session.post.call_args
    assert call.args[0] == "http://127.0.0.1:3000/send-media"
    assert call.kwargs["json"] == {
        "chatId": "15551234567@s.whatsapp.net",
        "filePath": str(sticker),
        "mediaType": "sticker",
    }


@pytest.mark.asyncio
async def test_send_sticker_missing_file_does_not_post(tmp_path):
    adapter = _make_adapter()
    adapter._http_session.post = MagicMock()
    result = await adapter.send_sticker("15551234567", str(tmp_path / "missing.webp"))
    assert not result.success
    assert "File not found" in result.error
    adapter._http_session.post.assert_not_called()


@pytest.mark.asyncio
async def test_ordinary_webp_image_does_not_opt_into_sticker(tmp_path):
    adapter = _make_adapter()
    image = tmp_path / "animated.webp"
    image.write_bytes(b"bridge handles ordinary image bytes")
    resp = MagicMock(status=200)
    resp.json = AsyncMock(return_value={"success": True, "messageId": "image-msg"})
    adapter._http_session.post = MagicMock(return_value=_AsyncCM(resp))

    result = await adapter.send_image_file("15551234567", str(image), caption="keep caption")

    assert result.success
    payload = adapter._http_session.post.call_args.kwargs["json"]
    assert payload["mediaType"] == "image"
    assert payload["caption"] == "keep caption"
    assert "isAnimated" not in payload


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    "Invalid WebP sticker container", "Animated stickers support at most 100 frames",
    "Stickers must be WebP files of at most 500000 bytes",
])
async def test_send_sticker_bridge_rejection_has_no_fallback(tmp_path, error):
    adapter = _make_adapter()
    sticker = tmp_path / "invalid.webp"
    sticker.write_bytes(b"invalid")
    resp = MagicMock(status=400)
    resp.text = AsyncMock(return_value=error)
    adapter._http_session.post = MagicMock(return_value=_AsyncCM(resp))
    result = await adapter.send_sticker("15551234567", str(sticker))
    assert not result.success
    assert error in result.error
    adapter._http_session.post.assert_called_once()


@pytest.mark.asyncio
async def test_send_sticker_disconnected_does_not_post(tmp_path):
    adapter = _make_adapter()
    adapter._running = False
    adapter._http_session.post = MagicMock()
    result = await adapter.send_sticker("15551234567", str(tmp_path / "sticker.webp"))
    assert not result.success
    assert result.error == "Not connected"
    adapter._http_session.post.assert_not_called()


@pytest.mark.asyncio
async def test_send_location_posts_to_bridge_location_endpoint():
    adapter = _make_adapter()
    resp = MagicMock(status=200)
    resp.json = AsyncMock(return_value={"success": True, "messageId": "loc-msg"})
    adapter._http_session.post = MagicMock(return_value=_AsyncCM(resp))

    result = await adapter.send_location(
        "15551234567",
        41.015,
        28.979,
        name="HQ",
        address="Example Street",
    )

    assert result.success
    assert result.message_id == "loc-msg"
    call = adapter._http_session.post.call_args
    assert call.args[0] == "http://127.0.0.1:3000/send-location"
    assert call.kwargs["json"] == {
        "chatId": "15551234567@s.whatsapp.net",
        "latitude": 41.015,
        "longitude": 28.979,
        "name": "HQ",
        "address": "Example Street",
    }


