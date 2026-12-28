"""Local image decoding and OCR in a separate, time-bounded process."""

import io
import json
import os
import shutil
import subprocess
import sys
import warnings
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

if __name__ != "__main__":
    from inbox import SetupError

CLOUD = os.getenv("MINI_CLOUD") == "1"
MAX_BYTES = (6 if CLOUD else 16) * 1024 * 1024
MAX_PIXELS = 6_000_000 if CLOUD else 24_000_000


class TooLarge(Exception):
    pass


class CappedBytes(io.BytesIO):
    """Telethon writes in chunks. Enforce the ceiling even if metadata is wrong."""

    def write(self, chunk):
        if self.tell() + len(chunk) > MAX_BYTES:
            raise TooLarge()
        return super().write(chunk)


def normalize(raw):
    if len(raw) > MAX_BYTES:
        raise TooLarge()
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as img:
            if img.width * img.height > MAX_PIXELS:
                raise TooLarge()
            if getattr(img, "is_animated", False):
                raise ValueError("animation")
            if CLOUD:
                img.draft("L", (1100, 1700))
                img.thumbnail((1550, 2700))
            im = ImageOps.exif_transpose(img).convert("RGBA")
            paper = Image.new("RGBA", im.size, "white")
            paper.alpha_composite(im)
            gray = ImageOps.autocontrast(paper.convert("L"))
            if gray.resize((1, 1)).getpixel((0, 0)) < 115:
                gray = ImageOps.invert(gray)
            gray.thumbnail((1550, 2700) if CLOUD else (3600, 5200))
            if gray.width < 1000 and gray.height < 2000:
                gray = gray.resize(
                    (gray.width * 2, gray.height * 2), Image.Resampling.LANCZOS
                )
            if CLOUD:
                gray.thumbnail((1550, 2700))
            out = io.BytesIO()
            gray.save(out, "PNG")
            return out.getvalue()


def vision(png):
    import objc
    import Vision
    from Foundation import NSData

    with objc.autorelease_pool():
        buf = NSData.dataWithBytes_length_(png, len(png))
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(False)
        req.setRecognitionLanguages_(["en-US"])
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(buf, {})
        ok, _ = handler.performRequests_error_([req], None)
        if not ok:
            raise RuntimeError("Vision unavailable")
        lines = []
        for result in req.results() or []:
            candidates = result.topCandidates_(1)
            if candidates:
                lines.append(str(candidates[0].string()))
        return "\n".join(lines)


def tesseract(png):
    if CLOUD:
        import tesserocr

        model = Path(sys.prefix) / "share" / "tessdata"
        with (
            Image.open(io.BytesIO(png)) as img,
            tesserocr.PyTessBaseAPI(
                path=str(model),
                lang="eng",
                psm=tesserocr.PSM.SINGLE_BLOCK,
                oem=tesserocr.OEM.LSTM_ONLY,
            ) as api,
        ):
            api.SetImage(img)
            first = api.GetUTF8Text().strip()
            scores = api.AllWordConfidences()
            if scores and min(scores) < 65:
                # A second scale often separates a price from an adjacent digit.
                # Prefer the second read only on a meaningful confidence gain.
                second = img.resize(
                    (max(1, int(img.width * 0.9)), max(1, int(img.height * 0.9)))
                )
                api.SetImage(second)
                alt = api.GetUTF8Text().strip()
                other = api.AllWordConfidences()
                if (
                    other
                    and abs(len(other) - len(scores)) <= len(scores) // 8
                    and sum(other) / len(other) > sum(scores) / len(scores) + 3
                    and len(alt) >= 0.85 * len(first)
                ):
                    return alt
            return first
    binary = shutil.which("tesseract")
    if not binary:
        raise RuntimeError("OCR unavailable")
    p = subprocess.run(
        [binary, "stdin", "stdout", "-l", "eng", "--psm", "6"],
        input=png,
        capture_output=True,
        check=True,
        timeout=30,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )
    return p.stdout.decode("utf-8", "replace").strip()


def recognize(raw):
    # No credentials, environment API keys or user-controlled filenames in this process.
    env = {
        k: os.environ[k]
        for k in ("HOME", "LANG", "PATH", "TMPDIR", "LC_ALL", "MINI_CLOUD")
        if k in os.environ
    }
    p = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        input=raw,
        env=env,
        capture_output=True,
        timeout=52,
        check=True,
    )
    return json.loads(p.stdout)


def check_engine():
    img = Image.new("L", (960, 140), "white")
    ImageDraw.Draw(img).text(
        (26, 27), "TEST 12345", font=ImageFont.load_default(65), fill=0
    )
    data = io.BytesIO()
    img.save(data, "PNG")
    try:
        result = recognize(data.getvalue())
        if "12345" in result.get("text", "").replace(" ", ""):
            return result["engine"]
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    raise SetupError(
        "OCR did not pass a local sample. On a Mac use the Watch launcher to install Vision "
        "or install Tesseract with English data and rerun the test."
    )


def worker(raw):
    try:
        png = normalize(raw)
    except (TooLarge, Image.DecompressionBombWarning, Image.DecompressionBombError):
        return {"state": "oversize"}
    except (ValueError, UnidentifiedImageError, OSError, SyntaxError):
        return {"state": "invalid image"}
    if sys.platform == "darwin":
        try:
            text, engine = vision(png), "Apple Vision"
        except Exception:  # noqa: BLE001 - fall back after a native framework exception
            text, engine = tesseract(png), "Tesseract"
    else:
        text, engine = tesseract(png), "Tesseract"
    return {
        "state": "read" if text.strip() else "no text",
        "text": text.strip(),
        "engine": engine,
    }


if __name__ == "__main__":
    print(json.dumps(worker(sys.stdin.buffer.read(MAX_BYTES + 1))))
