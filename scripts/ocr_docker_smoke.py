import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import django
django.setup()

from PIL import Image, ImageDraw

from superharry.ocr import OCR_PARAMETERS, run_paddle_ocr


def png_fixture(text="", *, rotated=False):
    image = Image.new("RGB", (320, 180), "white")
    if text:
        draw = ImageDraw.Draw(image)
        draw.text((20, 60), text, fill="black")
    if rotated:
        image = image.rotate(90, expand=True, fillcolor="white")
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def main():
    weights = os.environ.get("PADDLEOCR_WEIGHTS_DIR", "/opt/paddleocr")
    evidence = []

    for name, payload in (
        ("english", png_fixture("Hello from PaddleOCR")),
        ("spanish", png_fixture("Hola desde PaddleOCR")),
        ("rotated", png_fixture("Texto girado", rotated=True)),
        ("blank", png_fixture()),
    ):
        outcome = run_paddle_ocr(payload, weights_dir=weights, timeout_seconds=30)
        evidence.append((name, outcome["status"], outcome.get("reason", ""), outcome.get("text", "")))

    malformed = run_paddle_ocr(b"not an image", weights_dir=weights)
    evidence.append(("malformed", malformed["status"], malformed["reason"], malformed.get("text", "")))

    unavailable = run_paddle_ocr(png_fixture("Hello"), weights_dir="/missing/ocr-weights")
    evidence.append(("unavailable_weights", unavailable["status"], unavailable["reason"], unavailable.get("text", "")))

    oversized = io.BytesIO()
    Image.new("RGB", (OCR_PARAMETERS["max_side"] + 1, 1), "white").save(oversized, "PNG")
    pixel_limited = run_paddle_ocr(oversized.getvalue(), weights_dir=weights)
    evidence.append(("pixel_limit", pixel_limited["status"], pixel_limited["reason"], pixel_limited.get("text", "")))

    timed = run_paddle_ocr(png_fixture("Timeout test"), weights_dir=weights, timeout_seconds=0.001)
    evidence.append(("timeout", timed["status"], timed["reason"], timed.get("text", "")))

    print("OCR_DOCKER_EVIDENCE=" + repr(evidence))
    outcomes = {name: (status, reason, text) for name, status, reason, text in evidence}
    for name in ("english", "spanish", "rotated", "blank"):
        status = outcomes[name][0]
        if name == "blank":
            assert status == "blank", outcomes[name]
            assert outcomes[name][2] == "", outcomes[name]
        else:
            assert status == "complete", outcomes[name]
    assert "hello" in outcomes["english"][2].casefold(), outcomes["english"]
    assert "hola" in outcomes["spanish"][2].casefold(), outcomes["spanish"]
    assert outcomes["rotated"][2].strip(), outcomes["rotated"]
    assert outcomes["malformed"][:2] == ("failed", "malformed_input")
    assert outcomes["unavailable_weights"][:2] == ("failed", "unavailable_weights")
    assert outcomes["pixel_limit"][:2] == ("failed", "pixel_limit")
    assert outcomes["timeout"][:2] == ("failed", "timeout")
    required = {"english", "spanish", "rotated", "blank", "malformed", "unavailable_weights", "pixel_limit", "timeout"}
    observed = {name for name, _, _, _ in evidence}
    if not required.issubset(observed):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
