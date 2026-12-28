import os
import shutil


def main():
    target = os.environ.get("PADDLEOCR_HOME", "/opt/paddleocr")
    os.makedirs(target, exist_ok=True)
    os.environ.setdefault("PADDLEX_HOME", target)
    os.environ.setdefault("PADDLE_HOME", target)
    os.environ.setdefault("HOME", target)
    try:
        from paddleocr import PaddleOCR
    except (ImportError, OSError) as error:
        raise SystemExit(f"PaddleOCR is unavailable: {type(error).__name__}: {error}") from error
    for paddle_language in ("en", "es"):
        PaddleOCR(
            use_textline_orientation=True,
            lang=paddle_language,
            device="cpu",
            ocr_version="PP-OCRv5",
        )
    root_cache = os.path.expanduser("/root/.paddlex")
    if os.path.isdir(root_cache):
        shutil.copytree(root_cache, os.path.join(target, ".paddlex"), dirs_exist_ok=True)
    marker = os.path.join(target, "provisioned-v1")
    with open(marker, "w", encoding="ascii") as handle:
        handle.write("PaddleOCR CPU English and Spanish weights provisioned\n")


if __name__ == "__main__":
    main()
