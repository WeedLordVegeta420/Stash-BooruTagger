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
    """preprocess() turns one image into the model's input array (CPU, thread-safe);
    run() scores a stacked batch of them (serialised by the inference lock)."""

    device = "CPU"
    names: list[str]
    categories: list[str]

    def preprocess(self, image: Image.Image) -> np.ndarray:
        raise NotImplementedError

    def run(self, batch: np.ndarray) -> np.ndarray:
        raise NotImplementedError

    def results(self, probs: np.ndarray) -> list[dict]:
        order = np.argsort(-probs)
        out = []
        for i in order[:MAX_RESULTS]:
            p = float(probs[i])
            if p < MIN_SCORE:
                break
            out.append({"name": self.names[i], "category": self.categories[i], "score": round(p, 4)})
        return out


DEVICE_NAMES = {"CUDAExecutionProvider": "GPU (CUDA)", "DmlExecutionProvider": "GPU (DirectML)"}


class WDTagger(Tagger):
    """SmilingWolf's WD v3 taggers (https://huggingface.co/SmilingWolf)."""

    def __init__(self, info: ModelInfo):
        import onnxruntime as ort

        if hasattr(ort, "preload_dlls"):
            try:
                ort.preload_dlls()  # CUDA/cuDNN DLLs from the nvidia-* pip packages
            except Exception:  # noqa: BLE001 - CPU-only builds or missing libs: fall back below
                pass
        model_path = _download(info.repo, "model.onnx")
        csv_path = _download(info.repo, "selected_tags.csv")
        providers = [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider")
                     if p in ort.get_available_providers()]
        opts = ort.SessionOptions()
        opts.log_severity_level = 3  # hide the harmless "Memcpy nodes added" warning
        try:
            self.session = ort.InferenceSession(model_path, sess_options=opts, providers=providers)
        except Exception:  # noqa: BLE001 - e.g. CUDA present but unusable: use the CPU
            self.session = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.device = DEVICE_NAMES.get(self.session.get_providers()[0], "CPU")
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.size = int(inp.shape[1])  # NHWC
        self.names = []
        self.categories = []
        with open(csv_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                self.names.append(row["name"])
                cat = int(row["category"])
                self.categories.append(RATING if cat == 9 else CHARACTER if cat == 4 else GENERAL)

    def preprocess(self, image: Image.Image) -> np.ndarray:
        image = _to_rgb(image)
        # Pad to a white square, then resize to the model's input size.
        side = max(image.size)
        canvas = Image.new("RGB", (side, side), (255, 255, 255))
        canvas.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
        if side != self.size:
            canvas = canvas.resize((self.size, self.size), Image.BICUBIC)
        return np.ascontiguousarray(np.asarray(canvas, dtype=np.float32)[:, :, ::-1])  # RGB -> BGR, 0..255

    def run(self, batch: np.ndarray) -> np.ndarray:
        return self.session.run(None, {self.input_name: batch})[0]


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
        self.device = "GPU (TensorFlow)" if tf.config.list_physical_devices("GPU") else "CPU"
        self.model = tf.keras.models.load_model(_download(info.repo, "model-resnet_custom_v3.h5"), compile=False)
        _, self.height, self.width, _ = self.model.input_shape
        with open(_download(info.repo, "tags.txt"), encoding="utf-8") as f:
            self.names = [line.strip() for line in f if line.strip()]
        self.categories = [RATING if n.startswith("rating:") else GENERAL for n in self.names]

    def preprocess(self, image: Image.Image) -> np.ndarray:
        tf = self.tf
        arr = np.asarray(_to_rgb(image), dtype=np.float32)
        arr = tf.image.resize(arr, size=(self.height, self.width), method=tf.image.ResizeMethod.AREA,
                              preserve_aspect_ratio=True).numpy()
        # Centre on the model canvas, extending the edges (as deepdanbooru does).
        ph, pw = self.height - arr.shape[0], self.width - arr.shape[1]
        arr = np.pad(arr, ((ph // 2, ph - ph // 2), (pw // 2, pw - pw // 2), (0, 0)), mode="edge")
        return arr / 255.0

    def run(self, batch: np.ndarray) -> np.ndarray:
        return self.model.predict(batch, verbose=0).astype(np.float32)


_cache: dict[str, Tagger] = {}
_lock = threading.Lock()
# One inference at a time: the GPU (or CPU) is shared by the web UI and batch jobs.
infer_lock = threading.Lock()


def get_tagger(key: str) -> Tagger:
    info = MODELS.get(key)
    if info is None:
        raise ValueError(f"Unknown model {key!r}")
    with _lock:
        if key not in _cache:
            _cache.clear()  # keep one model in memory at a time
            _cache[key] = (WDTagger if info.kind == "wd" else DeepDanbooruTagger)(info)
        return _cache[key]


def loaded_device() -> str | None:
    """Device of the model currently in memory, without loading one."""
    with _lock:
        return next(iter(_cache.values())).device if _cache else None


def preprocess_bytes(tagger: Tagger, data: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(data)) as im:
        im.seek(0)  # first frame of animated images
        im.load()
        return tagger.preprocess(im)


def predict_arrays(tagger: Tagger, arrays: list[np.ndarray]) -> list[list[dict]]:
    """Score preprocessed images in one batch."""
    if not arrays:
        return []
    batch = np.stack(arrays)
    with infer_lock:
        probs = tagger.run(batch)
    return [tagger.results(p) for p in probs]


def predict_bytes(key: str, data: bytes) -> list[dict]:
    tagger = get_tagger(key)
    return predict_arrays(tagger, [preprocess_bytes(tagger, data)])[0]
