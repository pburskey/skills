---
name: vision-analysis
description: Analyze an image with an Ollama vision model to classify its primary subject. Use for image classification or to provide a subject label to another workflow.
---

# Vision analysis

Use `scripts/analyze_image_subject.py` to classify an image as `People`, `Landscapes`, or `Unclassified`.

## Workflow

1. Confirm the image path and obtain permission to send the image to the configured Ollama server.
2. Check for Python, `requests`, `Pillow`, a reachable Ollama server, and an available vision model. HEIC/HEIF also require `pillow-heif`. Ask before installing packages or pulling a model.
3. Run:

   ```bash
   python3 /path/to/vision-analysis/scripts/analyze_image_subject.py "/path/to/image"
   ```

4. Report the result. If analysis fails, report the error instead of inventing a category.

The image is auto-rotated, resized, and JPEG-encoded before transmission. The default server is `http://127.0.0.1:11434` and the default model is `qwen2.5vl:7b`. Override them with `--ollama-url` and `--model`; use `--timeout` and `--retries` to control requests. `--json` outputs an object with a `category` field; errors go to standard error and return a nonzero exit status.

`People` indicates human figures or faces dominate; `Landscapes` indicates scenery, nature, architecture, or a broad place view; `Unclassified` covers ambiguous images and screenshots or documents.