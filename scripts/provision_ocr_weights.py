import os
import shutil
import hashlib
import json


OCR_LANGUAGE_MODELS = {
    "en": "en_PP-OCRv5_mobile_rec",
    "es-419": "latin_PP-OCRv5_mobile_rec",
}
OCR_PADDLE_LANGUAGE_CODES = {
    "en": "en",
    "es-419": "es",
}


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
    for paddle_language in OCR_PADDLE_LANGUAGE_CODES.values():
        PaddleOCR(
            use_textline_orientation=True,
            lang=paddle_language,
            device="cpu",
            ocr_version="PP-OCRv5",
        )
    root_cache = os.path.expanduser("/root/.paddlex")
    if os.path.isdir(root_cache):
        shutil.copytree(root_cache, os.path.join(target, ".paddlex"), dirs_exist_ok=True)
    cache_root = os.path.join(target, ".paddlex", "official_models")
    cache_files = {}
    if os.path.isdir(cache_root):
        for root, _, filenames in os.walk(cache_root):
            for filename in filenames:
                path = os.path.join(root, filename)
                digest = hashlib.sha256()
                with open(path, "rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                cache_files[os.path.relpath(path, cache_root).replace("\\", "/")] = digest.hexdigest()
    manifest = {
        "paddleocr": "3.3.2",
        "paddlepaddle": "3.1.1",
        "ocr_version": "PP-OCRv5",
        "languages": OCR_LANGUAGE_MODELS,
        "runtime_languages": OCR_PADDLE_LANGUAGE_CODES,
        "cache_files": cache_files,
    }
    with open(os.path.join(target, "weights.json"), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, sort_keys=True)
    marker = os.path.join(target, "provisioned-v1")
    with open(marker, "w", encoding="ascii") as handle:
        handle.write("PaddleOCR CPU English and Spanish weights provisioned\n")
    with open(os.path.join(target, "weights.json"), "r", encoding="utf-8") as handle:
        provisioned = json.load(handle)
    cache_root = os.path.join(target, ".paddlex", "official_models")
    for relative, expected in provisioned["cache_files"].items():
        path = os.path.normpath(os.path.join(cache_root, *relative.split("/")))
        if not os.path.isfile(path):
            raise SystemExit("Provisioned OCR weight cache file is missing")
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise SystemExit("Provisioned OCR weight cache digest mismatch")


if __name__ == "__main__":
    main()
