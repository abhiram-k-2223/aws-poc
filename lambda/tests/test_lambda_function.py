"""Unit tests for the thumbnail Lambda handler using a fake S3 client."""

from __future__ import annotations

import importlib.util
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

LAMBDA_PATH = Path(__file__).resolve().parents[1] / "lambda_function.py"
_SPEC = importlib.util.spec_from_file_location("ticketdesk_lambda_function", LAMBDA_PATH)
assert _SPEC is not None and _SPEC.loader is not None
lambda_function = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(lambda_function)


class FakeS3:
    def __init__(self, objects: dict[tuple[str, str], bytes] | None = None) -> None:
        self.objects = dict(objects or {})
        self.downloads: list[tuple[str, str]] = []
        self.uploads: list[dict] = []
        self.fail_upload = False

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        self.downloads.append((bucket, key))
        if (bucket, key) not in self.objects:
            raise RuntimeError("NoSuchKey")
        Path(filename).write_bytes(self.objects[(bucket, key)])

    def upload_file(self, filename: str, bucket: str, key: str, ExtraArgs: dict | None = None) -> None:
        if self.fail_upload:
            raise RuntimeError("AccessDenied")
        body = Path(filename).read_bytes()
        self.uploads.append({"Bucket": bucket, "Key": key, "ExtraArgs": ExtraArgs, "Body": body})
        self.objects[(bucket, key)] = body


def event_for(key: str, bucket: str = "attachments-bucket") -> dict:
    return {"Records": [{"s3": {"bucket": {"name": bucket}, "object": {"key": key}}}]}


def png_bytes(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def use_fake_s3(monkeypatch):
    def install(fake: FakeS3) -> FakeS3:
        monkeypatch.setattr(lambda_function, "_get_s3_client", lambda: fake)
        return fake

    return install


def test_skips_key_outside_attachments_prefix_and_does_not_touch_s3(use_fake_s3):
    fake = use_fake_s3(FakeS3())
    for key in ("thumbnails/1/abc.jpg", "other/1/abc/file.png", "attachments/", "attachments/1/abc/"):
        result = lambda_function.handler(event_for(key))
        assert result["skipped"] is True
    assert fake.downloads == []
    assert fake.uploads == []


@pytest.mark.parametrize(
    "key",
    [
        "attachments/1/abc",
        "attachments/1/abc/extra/part.png",
        "attachments//abc/file.png",
        "attachments/1//file.png",
    ],
)
def test_skips_unexpected_attachment_key_layout(key: str, use_fake_s3):
    fake = use_fake_s3(FakeS3())
    result = lambda_function.handler(event_for(key))
    assert result["skipped"] is True
    assert result["reason"] == "unexpected attachment key layout"
    assert fake.downloads == []
    assert fake.uploads == []


def test_skips_pdf_without_downloading(use_fake_s3):
    fake = use_fake_s3(FakeS3())
    result = lambda_function.handler(event_for("attachments/12/abc-123/manual.PDF"))
    assert result == {"skipped": True, "reason": "not an image"}
    assert fake.downloads == []
    assert fake.uploads == []


@pytest.mark.parametrize("data", [b"%PDF-1.7 fake pdf bytes", b"just some text", b"\x89PNG\r\n\x1a\ncorrupt"])
def test_skips_non_image_and_corrupt_data(use_fake_s3, data: bytes):
    fake = use_fake_s3(FakeS3({("bucket", "attachments/3/abc/notes.bin"): data}))
    result = lambda_function.handler(event_for("attachments/3/abc/notes.bin", bucket="bucket"))
    assert result["skipped"] is True
    assert fake.uploads == []


def test_rgba_image_gets_white_background_320_jpeg_and_url_decoded_key(use_fake_s3):
    image = Image.new("RGBA", (800, 400), (255, 0, 0, 0))
    pixels = image.load()
    for x in range(400, 800):
        for y in range(400):
            pixels[x, y] = (220, 20, 20, 255)
    fake = use_fake_s3(
        FakeS3(
            {
                ("attachments-bucket", "attachments/7/uuid-1/My Photo (1).png"): png_bytes(image),
            }
        )
    )

    result = lambda_function.handler(
        event_for("attachments/7/uuid-1/My%20Photo%20%281%29.png")
    )

    assert result == {"skipped": False, "thumbnail_key": "thumbnails/7/uuid-1.jpg"}
    assert fake.downloads == [("attachments-bucket", "attachments/7/uuid-1/My Photo (1).png")]
    assert len(fake.uploads) == 1
    upload = fake.uploads[0]
    assert upload["Bucket"] == "attachments-bucket"
    assert upload["Key"] == "thumbnails/7/uuid-1.jpg"
    assert upload["ExtraArgs"] == {"ContentType": "image/jpeg"}
    assert upload["Body"].startswith(b"\xff\xd8\xff")

    with Image.open(BytesIO(upload["Body"])) as thumbnail:
        assert thumbnail.format == "JPEG"
        assert thumbnail.mode == "RGB"
        assert thumbnail.size == (320, 160)
        assert max(thumbnail.size) <= 320
        left = thumbnail.getpixel((10, 80))
        right = thumbnail.getpixel((300, 80))
    assert all(channel >= 235 for channel in left), left
    assert right[0] >= 180 and right[1] <= 70 and right[2] <= 70, right


def test_palette_transparency_is_flattened_on_white(use_fake_s3):
    palette_image = Image.new("P", (400, 200), 0)
    palette = []
    for index in range(256):
        palette.extend((0, 180, 0) if index == 1 else (0, 0, 0))
    palette_image.putpalette(palette)
    palette_image.paste(1, (200, 0, 400, 200))
    palette_image.info["transparency"] = 0
    buffer = BytesIO()
    palette_image.save(buffer, format="PNG", transparency=0)
    fake = use_fake_s3(
        FakeS3({("bucket", "attachments/8/uuid-2/logo.png"): buffer.getvalue()})
    )

    result = lambda_function.handler(event_for("attachments/8/uuid-2/logo.png", bucket="bucket"))

    assert result == {"skipped": False, "thumbnail_key": "thumbnails/8/uuid-2.jpg"}
    with Image.open(BytesIO(fake.uploads[0]["Body"])) as thumbnail:
        assert thumbnail.size == (320, 160)
        left = thumbnail.getpixel((20, 80))
        right = thumbnail.getpixel((300, 80))
    assert all(channel >= 230 for channel in left), left
    assert right[1] >= 130 and right[0] <= 60 and right[2] <= 60, right


def test_small_exif_rotated_jpeg_is_oriented_correctly(use_fake_s3):
    image = Image.new("RGB", (200, 100), (30, 80, 200))
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees clockwise for display
    buffer = BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    fake = use_fake_s3(
        FakeS3({("bucket", "attachments/9/uuid-3/rotated.jpg"): buffer.getvalue()})
    )

    result = lambda_function.handler(event_for("attachments/9/uuid-3/rotated.jpg", bucket="bucket"))

    assert result["skipped"] is False
    with Image.open(BytesIO(fake.uploads[0]["Body"])) as thumbnail:
        assert thumbnail.format == "JPEG"
        assert thumbnail.size == (100, 200)


def test_malformed_event_is_skipped(use_fake_s3):
    use_fake_s3(FakeS3())
    assert lambda_function.handler({})["skipped"] is True
    assert lambda_function.handler({"Records": []})["skipped"] is True
    assert lambda_function.handler({"Records": [{"s3": {}}]})["skipped"] is True


def test_download_failure_is_logged_and_reraised(use_fake_s3):
    use_fake_s3(FakeS3())
    with pytest.raises(RuntimeError, match="NoSuchKey"):
        lambda_function.handler(event_for("attachments/1/uuid/missing.png", bucket="bucket"))


def test_upload_failure_is_logged_and_reraised(use_fake_s3):
    image = Image.new("RGB", (40, 40), (10, 10, 10))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    fake = use_fake_s3(
        FakeS3({("bucket", "attachments/1/uuid/ok.png"): buffer.getvalue()})
    )
    fake.fail_upload = True
    with pytest.raises(RuntimeError, match="AccessDenied"):
        lambda_function.handler(event_for("attachments/1/uuid/ok.png", bucket="bucket"))
