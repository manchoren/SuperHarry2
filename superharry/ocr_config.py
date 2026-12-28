OCR_PADDLEOCR_VERSION = "3.3.2"
OCR_PADDLEPADDLE_VERSION = "3.1.1"
OCR_PPOCR_VERSION = "PP-OCRv5"

OCR_LANGUAGE_MODELS = {
    "en": "en_PP-OCRv5_mobile_rec",
    "es-419": "latin_PP-OCRv5_mobile_rec",
}
OCR_PADDLE_LANGUAGE_CODES = {
    "en": "en",
    "es-419": "es",
}

OCR_ENGINE_VERSION = (
    f"paddleocr-{OCR_PADDLEOCR_VERSION}"
    f"-paddlepaddle-{OCR_PADDLEPADDLE_VERSION}"
    f"-pp-ocrv5-en-es-419"
)
OCR_PARAMETERS = {
    "language": "en+es-419",
    "max_pixels": 4000000,
    "max_side": 8192,
    "timeout_seconds": 30,
}


def build_ocr_weight_manifest(cache_files):
    return {
        "paddleocr": OCR_PADDLEOCR_VERSION,
        "paddlepaddle": OCR_PADDLEPADDLE_VERSION,
        "ocr_version": OCR_PPOCR_VERSION,
        "languages": OCR_LANGUAGE_MODELS,
        "runtime_languages": OCR_PADDLE_LANGUAGE_CODES,
        "cache_files": cache_files,
    }


def ocr_weight_manifest_matches_profile(manifest):
    if not isinstance(manifest, dict):
        return False
    return (
        manifest.get("paddleocr") == OCR_PADDLEOCR_VERSION
        and manifest.get("paddlepaddle") == OCR_PADDLEPADDLE_VERSION
        and manifest.get("ocr_version") == OCR_PPOCR_VERSION
        and manifest.get("languages") == OCR_LANGUAGE_MODELS
        and manifest.get("runtime_languages") == OCR_PADDLE_LANGUAGE_CODES
    )
