"""Booru-style image taggers: WD14 (ONNX) and DeepDanbooru (TensorFlow, optional)."""
from __future__ import annotations

import csv
import os
import io
import threading
from dataclasses import dataclass

import numpy as np
from PIL import Image

from .config import MODELS_DIR

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# Scores below this are never returned to the UI.
MIN_SCORE = 0.05
MAX_RESULTS = 200

GENERAL, CHARACTER, RATING = "general", "character", "rating"


@dataclass(frozen=True)
class ModelInfo:
    key: str
    label: str
    kind: str  # "wd" | "deepdanbooru"
    repo: str


MODELS: dict[str, ModelInfo] = {
    m.key: m
    for m in [
        ModelInfo("wd-vit-tagger-v3", "WD ViT v3 (fast, recommended)", "wd", "SmilingWolf/wd-vit-tagger-v3"),
        ModelInfo("wd-swinv2-tagger-v3", "WD SwinV2 v3", "wd", "SmilingWolf/wd-swinv2-tagger-v3"),
        ModelInfo("wd-convnext-tagger-v3", "WD ConvNeXt v3", "wd", "SmilingWolf/wd-convnext-tagger-v3"),
        ModelInfo("wd-vit-large-tagger-v3", "WD ViT Large v3 (slow, accurate)", "wd", "SmilingWolf/wd-vit-large-tagger-v3"),
        ModelInfo("wd-eva02-large-tagger-v3", "WD EVA02 Large v3 (slow, most accurate)", "wd", "SmilingWolf/wd-eva02-large-tagger-v3"),
        ModelInfo("deepdanbooru", "DeepDanbooru v3 (needs TensorFlow)", "deepdanbooru", "public-data/DeepDanbooru"),
    ]
}


def _download(repo: str, filename: str) -> str:
    from huggingface_hub import hf_hub_download

    return hf_hub_download(repo, filename, cache_dir=str(MODELS_DIR))


def _to_rgb(image: Image.Image) -> Image.Image:
    """Flatten transparency onto white and return an RGB image."""
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        image = image.convert("RGBA")
        bg = Image.new("RGBA", image.size, (255, 255, 255, 255))
        bg.alpha_composite(image)
        image = bg
    return image.convert("RGB")


class Tagger:
    def predict(self, image: Image.Image) -> list[dict]:
        raise NotImplementedError

    @staticmethod
    def _results(names, categories, probs) -> list[dict]:
        order = np.argsort(-probs)
        out = []
        for i in order[:MAX_RESULTS]:
            p = float(probs[i])
            if p < MIN_SCORE:
                break
            out.append({"name": names[i], "category": categories[i], "score": round(p, 4)})
        return out


class WDTagger(Tagger):
    """SmilingWolf's WD v3 taggers (https://huggingface.co/SmilingWolf)."""

    def __init__(self, info: ModelInfo):
        import onnxruntime as ort

        model_path = _download(info.repo, "model.onnx")
        csv_path = _download(info.repo, "selected_tags.csv")
        providers = [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider")
                     if p in ort.get_available_providers()]
        self.session = ort.InferenceSession(model_path, providers=providers)
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.size = int(inp.shape[1])  # NHWC
        self.names: list[str] = []
        self.categories: list[str] = []
        with open(csv_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                self.names.append(row["name"])
                cat = int(row["category"])
                self.categories.append(RATING if cat == 9 else CHARACTER if cat == 4 else GENERAL)

    def predict(self, image: Image.Image) -> list[dict]:
        image = _to_rgb(image)
        # Pad to a white square, then resize to the model's input size.
        side = max(image.size)
        canvas = Image.new("RGB", (side, side), (255, 255, 255))
        canvas.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
        if side != self.size:
            canvas = canvas.resize((self.size, self.size), Image.BICUBIC)
        arr = np.asarray(canvas, dtype=np.float32)[:, :, ::-1]  # RGB -> BGR, 0..255
        arr = np.ascontiguousarray(arr[None, ...])
        probs = self.session.run(None, {self.input_name: arr})[0][0]
        return self._results(self.names, self.categories, probs)


class DeepDanbooruTagger(Tagger):
    """The model used by https://huggingface.co/spaces/hysts/DeepDanbooru."""

    def __init__(self, info: ModelInfo):
        try:
            import tensorflow as tf
        except ImportError as e:
            raise RuntimeError(
                "DeepDanbooru needs TensorFlow: run  .venv\\Scripts\\pip install -r requirements-deepdanbooru.txt"
            ) from e
        self.tf = tf
        self.model = tf.keras.models.load_model(_download(info.repo, "model-resnet_custom_v3.h5"), compile=False)
        _, self.height, self.width, _ = self.model.input_shape
        with open(_download(info.repo, "tags.txt"), encoding="utf-8") as f:
            self.names = [line.strip() for line in f if line.strip()]
        self.categories = [RATING if n.startswith("rating:") else GENERAL for n in self.names]

    def predict(self, image: Image.Image) -> list[dict]:
        tf = self.tf
        arr = np.asarray(_to_rgb(image), dtype=np.float32)
        arr = tf.image.resize(arr, size=(self.height, self.width), method=tf.image.ResizeMethod.AREA,
                              preserve_aspect_ratio=True).numpy()
        # Centre on the model canvas, extending the edges (as deepdanbooru does).
        ph, pw = self.height - arr.shape[0], self.width - arr.shape[1]
        arr = np.pad(arr, ((ph // 2, ph - ph // 2), (pw // 2, pw - pw // 2), (0, 0)), mode="edge")
        arr = arr / 255.0
        probs = self.model.predict(arr[None, ...], verbose=0)[0].astype(np.float32)
        return self._results(self.names, self.categories, probs)


_cache: dict[str, Tagger] = {}
_lock = threading.Lock()


def get_tagger(key: str) -> Tagger:
    info = MODELS.get(key)
    if info is None:
        raise ValueError(f"Unknown model {key!r}")
    with _lock:
        if key not in _cache:
            _cache.clear()  # keep one model in memory at a time
            _cache[key] = (WDTagger if info.kind == "wd" else DeepDanbooruTagger)(info)
        return _cache[key]


def predict_bytes(key: str, data: bytes) -> list[dict]:
    tagger = get_tagger(key)
    with Image.open(io.BytesIO(data)) as im:
        im.seek(0)  # first frame of animated images
        im.load()
        return tagger.predict(im)
