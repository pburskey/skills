#!/usr/bin/env python3
"""Classify an image's primary subject using an Ollama vision model."""
import argparse
import base64
import io
import json
import sys
import time

import requests
from PIL import Image, ImageOps

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    pass

OLLAMA_URL = "http://127.0.0.1:11434"
VISION_MODEL = "qwen2.5vl:7b"


def check_ollama(base_url, model):
    """Preflight check. Returns True if the server answers."""
    try:
        r = requests.get(f"{base_url}/api/tags", timeout=5)
        r.raise_for_status()
    except requests.RequestException as e:
        print(f"WARNING: Ollama not reachable at {base_url} ({e}).", file=sys.stderr)
        return False
    try:
        names = {m.get("name") for m in r.json().get("models", [])}
        if model not in names:
            print(f"WARNING: model '{model}' not listed by Ollama (try: ollama pull {model}).", file=sys.stderr)
    except ValueError:
        pass
    return True


def prepare_image_b64(image_path, max_edge=1024):
    """Downsize, auto-rotate and JPEG-encode an image for the vision model."""
    with Image.open(image_path) as img:
        img = ImageOps.exif_transpose(img)
        img.thumbnail((max_edge, max_edge))
        if img.mode in ("I;16", "I;16L", "I;16B", "I"):
            img = img.point(lambda v: v * (1 / 256)).convert("L")
        img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def classify_image_with_ollama(image_path, args):
    """Return a category, or None if classification could not be completed."""
    try:
        b64 = prepare_image_b64(image_path)
    except Exception as e:
        print(f"-> Could not prepare image for the model: {e}", file=sys.stderr)
        return None

    payload = {
        "model": args.model,
        "messages": [{
            "role": "user",
            "content": (
                "Analyze this photo. Reply with ONLY one word: 'People' (if human "
                "faces/figures are primary), 'Landscapes' (if nature, architecture, or "
                "wide scenery dominates), or 'Unclassified' (if ambiguous/screenshots). "
                "No punctuation."
            ),
            "images": [b64],
        }],
        "stream": False,
        "options": {"temperature": 0.1},
    }
    chat_url = f"{args.ollama_url.rstrip('/')}/api/chat"
    for attempt in range(1, args.retries + 1):
        try:
            r = requests.post(chat_url, json=payload, timeout=args.timeout)
            r.raise_for_status()
            text = r.json().get("message", {}).get("content", "").strip().lower()
            if not text:
                raise ValueError("empty response from model")
            if "people" in text:
                return "People"
            if "landscape" in text:
                return "Landscapes"
            return "Unclassified"
        except (requests.RequestException, ValueError) as e:
            print(f"-> Ollama attempt {attempt}/{args.retries} failed: {e}", file=sys.stderr)
            if attempt < args.retries:
                time.sleep(2)
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="Image to analyze")
    parser.add_argument("--ollama-url", default=OLLAMA_URL, help="Ollama base URL")
    parser.add_argument("--model", default=VISION_MODEL, help="Ollama vision model")
    parser.add_argument("--timeout", type=int, default=180, help="Seconds per request")
    parser.add_argument("--retries", type=int, default=2, help="Number of attempts")
    parser.add_argument("--json", action="store_true", help="Output a JSON object")
    args = parser.parse_args(argv)
    if args.retries < 1 or args.timeout < 1:
        parser.error("--retries and --timeout must be positive")
    category = classify_image_with_ollama(args.image, args)
    if category is None:
        return 1
    print(json.dumps({"category": category}) if args.json else category)
    return 0


if __name__ == "__main__":
    sys.exit(main())