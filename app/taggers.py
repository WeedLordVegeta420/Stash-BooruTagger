"""Booru-style image taggers, all ONNX: WD, Camie Tagger and DanbooruTagQuery."""
from __future__ import annotations

import csv
import json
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
    kind: str  # "wd" | "camie" | "tagquery" | "pixai"
    repo: str
    revision: str | None = None  # a commit, for repos that might change under us (checked against the original)
    path: str = ""  # the folder in the repo, for repos holding several models
    batch: int = 8  # images run together in a job (DanbooruTagQuery: 1, PixAI: 4, see below)

    @property
    def suggested(self) -> dict:
        """The thresholds the Settings page suggests for this model (SUGGESTED)."""
        return dict(zip(SUGGESTED_FIELDS, SUGGESTED[self.key]))


# Thresholds at which each model ticks (and auto-applies) as many tags and characters as WD ViT does
# at the app's defaults: measured on 1,496 random images from one large library, counting only the
# tags both models know. (Each model's scores run differently, so the same number means different
# things: Camie's 0.59 is ViT's 0.35.)
SUGGESTED_FIELDS = ("threshold", "character_threshold", "batch_auto_threshold", "batch_auto_character_threshold")
SUGGESTED = {
    "wd-vit-tagger-v3": (0.35, 0.85, 0.85, 0.95),
    "wd-swinv2-tagger-v3": (0.36, 0.88, 0.86, 0.95),
    "wd-eva02-large-tagger-v3": (0.49, 0.86, 0.90, 0.95),
    "wd-eva02-tagger-2026-canary": (0.56, 0.64, 0.87, 0.77),
    "camie-tagger-v2": (0.59, 0.75, 0.81, 0.88),
    "danbooru-tag-query-l16": (0.35, 0.65, 0.88, 0.98),
    "danbooru-tag-query-b16": (0.34, 0.73, 0.86, 0.95),
    "pixai-tagger-v1": (0.19, 0.83, 0.68, 0.98),
}


MODELS: dict[str, ModelInfo] = {
    m.key: m
    for m in [
        ModelInfo("wd-vit-tagger-v3", "WD ViT v3 (fast, recommended)", "wd", "SmilingWolf/wd-vit-tagger-v3"),
        ModelInfo("wd-swinv2-tagger-v3", "WD SwinV2 v3 (fast, a little more accurate than ViT)", "wd", "SmilingWolf/wd-swinv2-tagger-v3"),
        ModelInfo("wd-eva02-large-tagger-v3", "WD EVA02 Large v3 (slow, most accurate)", "wd", "SmilingWolf/wd-eva02-large-tagger-v3"),
        # ashen-sensored/wd-eva02-tagger-2026-canary, retrained from EVA02 Large v3 on Danbooru to May 2026
        # (16,473 tags, 6,000 of them new), as converted to ONNX by Misaka41Z: this revision gives the
        # original's scores to within 0.00001.
        ModelInfo("wd-eva02-tagger-2026-canary", "WD EVA02 2026 Canary (slow, newest tags)",
                  "wd", "Misaka41Z/wd-eva02-tagger-2026-canary-onnx-v2", "0a86acfa093b33b8818667820e52fc5eccf27ff8"),
        ModelInfo("camie-tagger-v2", "Camie Tagger v2 (70,000 tags, with series)", "camie", "Camais03/camie-tagger-v2",
                  "7d40c1b85b86ab4f607b2caf26b1b50c99db743e"),
        # DanbooruTagQuery's tag query head needs 2-4 GB of GPU memory more per image in a batch (a
        # batch of 8 doesn't fit in 12 GB), and batching gains it little: one image at a time.
        ModelInfo("danbooru-tag-query-l16", "DanbooruTagQuery L/16 (slow, accurate; no ratings)", "tagquery",
                  "realphongha/danbooru-tag-query", "d2f8da27a23db4adf95c3e663af183b92784ad3e",
                  "models/DanbooruTagQuery_l16_448x448", batch=1),
        ModelInfo("danbooru-tag-query-b16", "DanbooruTagQuery B/16 (fast; no ratings)", "tagquery",
                  "realphongha/danbooru-tag-query", "d2f8da27a23db4adf95c3e663af183b92784ad3e",
                  "models/DanbooruTagQuery_b16_448x448", batch=1),
        # pixai-labs/pixai-tagger-v1.0 (Danbooru to May 2026, 1008 x 1008), as converted to ONNX by
        # Mexes: this revision's fused-attention file gives the original's scores to within 0.003. It
        # needs about 2.4 GB of GPU memory at a batch of 4; larger batches are no faster.
        ModelInfo("pixai-tagger-v1", "PixAI Tagger v1.0 (slowest, newest characters)", "pixai",
                  "Mexes/pixai-tagger-v1.0-onnx-fp32-fp16-int8", "3b3ba424e3eff2ef07eb30ea145db22e594cea21",
                  batch=4),
    ]
}


def _download(repo: str, filename: str, revision: str | None = None) -> str:
    from huggingface_hub import hf_hub_download

    return hf_hub_download(repo, filename, revision=revision, cache_dir=str(MODELS_DIR))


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


def _onnx_session(model_path: str):
    """An ONNX Runtime session on the GPU when there's a usable one, else the CPU."""
    import onnxruntime as ort

    if hasattr(ort, "preload_dlls"):
        try:
            ort.preload_dlls()  # CUDA/cuDNN DLLs from the nvidia-* pip packages
        except Exception:  # noqa: BLE001 - CPU-only builds or missing libs: fall back below
            pass
    providers = [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider")
                 if p in ort.get_available_providers()]
    opts = ort.SessionOptions()
    opts.log_severity_level = 3  # hide the harmless "Memcpy nodes added" warning
    try:
        return ort.InferenceSession(model_path, sess_options=opts, providers=providers)
    except Exception:  # noqa: BLE001 - e.g. CUDA present but unusable: use the CPU
        return ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])


class WDTagger(Tagger):
    """SmilingWolf's WD v3 taggers (https://huggingface.co/SmilingWolf), and models made from them in
    the same form. Those exported from timm (the 2026 canary) take channels first, scaled to -1..1;
    SmilingWolf's take channels last, 0..255; both BGR, as the models were trained (the canary given
    RGB sees blue skin on everyone). The input's shape tells them apart."""

    def __init__(self, info: ModelInfo):
        model_path = _download(info.repo, "model.onnx", info.revision)
        csv_path = _download(info.repo, "selected_tags.csv", info.revision)
        self.session = _onnx_session(model_path)
        self.device = DEVICE_NAMES.get(self.session.get_providers()[0], "CPU")
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.channels_first = inp.shape[1] == 3
        self.size = int(inp.shape[2] if self.channels_first else inp.shape[1])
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
        arr = np.asarray(canvas, dtype=np.float32)
        if self.channels_first:
            return np.ascontiguousarray((arr[:, :, ::-1] / 127.5 - 1.0).transpose(2, 0, 1))  # BGR, -1..1
        return np.ascontiguousarray(arr[:, :, ::-1])  # RGB -> BGR, 0..255

    def run(self, batch: np.ndarray) -> np.ndarray:
        return self.session.run(None, {self.input_name: batch})[0]


class FitPadTagger(Tagger):
    """Models that take the picture fitted inside a square (keeping its shape) on a plain padding
    colour, ImageNet-normalised, channels first, and give logits. Subclasses read their tags."""

    PAD = (0, 0, 0)
    RESAMPLE = Image.BILINEAR
    OUTPUT: str | None = None  # the output holding the scores (None: the first)
    LOGITS = True  # False: the model gives probabilities already
    MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

    def _open(self, model_path: str) -> None:
        self.session = _onnx_session(model_path)
        self.device = DEVICE_NAMES.get(self.session.get_providers()[0], "CPU")
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.size = int(inp.shape[2])  # NCHW

    def _tags(self, tags: list[str], category: list[str | None]) -> None:
        """names and categories by output index; a None category is never suggested."""
        self.names, self.categories = tags, category
        self.dropped = np.array([c is None for c in category])

    def preprocess(self, image: Image.Image) -> np.ndarray:
        image = _to_rgb(image)
        scale = self.size / max(image.size)
        w, h = max(1, int(image.width * scale)), max(1, int(image.height * scale))
        if (w, h) != image.size:
            image = image.resize((w, h), self.RESAMPLE)
        canvas = Image.new("RGB", (self.size, self.size), self.PAD)
        canvas.paste(image, ((self.size - w) // 2, (self.size - h) // 2))
        arr = (np.asarray(canvas, dtype=np.float32) / 255.0 - self.MEAN) / self.STD
        return np.ascontiguousarray(arr.transpose(2, 0, 1))

    def run(self, batch: np.ndarray) -> np.ndarray:
        logits = self.session.run([self.OUTPUT] if self.OUTPUT else None, {self.input_name: batch})[0]
        probs = 1.0 / (1.0 + np.exp(-logits)) if self.LOGITS else np.array(logits, dtype=np.float32)
        probs[:, self.dropped] = 0.0
        return probs.astype(np.float32)


class CamieTagger(FitPadTagger):
    """Camie Tagger v2 (https://huggingface.co/Camais03/camie-tagger-v2): 70,527 Danbooru tags.
    Series (copyright) tags count as general tags, as Stash keeps series as tags; artist, year and
    meta tags (bad_id, commentary...) are left out, as the WD models have none."""

    CATEGORIES = {"general": GENERAL, "copyright": GENERAL, "character": CHARACTER, "rating": RATING}
    PAD = (124, 116, 104)  # the ImageNet mean, as Camie pads
    RESAMPLE = Image.LANCZOS
    OUTPUT = "refined_predictions"

    def __init__(self, info: ModelInfo):
        name = info.repo.split("/")[-1]
        self._open(_download(info.repo, f"{name}.onnx", info.revision))
        with open(_download(info.repo, f"{name}-metadata.json", info.revision), encoding="utf-8") as f:
            mapping = json.load(f)["dataset_info"]["tag_mapping"]
        by_index, category_of = mapping["idx_to_tag"], mapping["tag_to_category"]
        tags = [by_index[str(i)] for i in range(len(by_index))]
        cats = [self.CATEGORIES.get(category_of.get(tag, "")) for tag in tags]
        self._tags([tag.removeprefix("rating_") if c == RATING else tag for tag, c in zip(tags, cats)], cats)  # rating_general -> general


class TagQueryTagger(FitPadTagger):
    """DanbooruTagQuery (https://huggingface.co/realphongha/danbooru-tag-query): DINOv3 with a tag
    query head, 11,424 Danbooru tags (general, character and series; no ratings). Its repo holds
    several sizes, each in its own folder (ModelInfo.path). Padded black and resized bilinear, as
    its own predictor does."""

    CATEGORIES = {0: GENERAL, 3: GENERAL, 4: CHARACTER}  # general, copyright (series), character

    def __init__(self, info: ModelInfo):
        def get(name: str) -> str:
            return _download(info.repo, f"{info.path}/{name}", info.revision)

        self._open(get("model.onnx"))
        with open(get("tag_to_id.json"), encoding="utf-8") as f:
            ids = json.load(f)
        with open(get("tag_category.json"), encoding="utf-8") as f:
            category_of = json.load(f)
        tags = [""] * len(ids)
        for tag, i in ids.items():
            tags[i] = tag
        self._tags(tags, [self.CATEGORIES.get(category_of.get(tag, 0)) for tag in tags])


class PixAITagger(FitPadTagger):
    """PixAI Tagger v1.0 (https://huggingface.co/pixai-labs/pixai-tagger-v1.0): 30,877 Danbooru tags at
    1008 x 1008. Padded black, resized bilinear and scaled to -1..1, as its own processor does; its
    scores come out as probabilities. Series count as general tags (as for Camie); style (artist) and
    meta tags are left out."""

    CATEGORIES = {0: GENERAL, 3: GENERAL, 4: CHARACTER, 9: RATING}  # 1: style, 5: meta
    RATINGS = {"rating:g": "general", "rating:s": "sensitive", "rating:q": "questionable", "rating:e": "explicit"}
    MEAN = np.array([0.5, 0.5, 0.5], dtype=np.float32)
    STD = np.array([0.5, 0.5, 0.5], dtype=np.float32)
    LOGITS = False

    def __init__(self, info: ModelInfo):
        self._open(_download(info.repo, "model_fp16_mha.onnx", info.revision))
        names, cats = [], []
        with open(_download(info.repo, "selected_tags.csv", info.revision), newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):  # in output order (tag_id 0, 1, ...)
                names.append(self.RATINGS.get(row["name"], row["name"]))
                cats.append(self.CATEGORIES.get(int(row["category"])))
        self._tags(names, cats)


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
            _cache[key] = {"wd": WDTagger, "camie": CamieTagger, "tagquery": TagQueryTagger,
                           "pixai": PixAITagger}[info.kind](info)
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
