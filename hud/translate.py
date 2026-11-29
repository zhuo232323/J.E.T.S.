# -*- coding: utf-8 -*-
"""本地离线翻译：OPUS-MT + CTranslate2，只翻搜索结果标题。

模型放在项目目录 ``models/`` 下，不联网、不调用第三方翻译接口。默认关闭，
由设置页开关控制；只有搜索结果标题会送进来，且结果按原文缓存。
"""
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

LOG = logging.getLogger("jmhud.translate")

MODEL_JA_EN = "opus-mt-ja-en-ct2"
MODEL_EN_ZH = "opus-mt-en-zh-ct2"
MODEL_FILES = ("model.bin", "config.json", "shared_vocabulary.json", "source.spm", "target.spm")

_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_ASCII_RE = re.compile(r"[A-Za-z]")
_SPACE_RE = re.compile(r"\s+")
_SPECIAL = {"</s>", "<s>", "<pad>", "<unk>"}


class TranslationError(ValueError):
    """翻译不可用或输入不合法。"""


class LocalTranslator:
    def __init__(self, models_dir, cache_path, settings_path=None, max_cache=4000):
        self.models_dir = Path(models_dir)
        self.cache_path = Path(cache_path)
        self.settings_path = Path(settings_path) if settings_path else self.cache_path.with_name("translate.json")
        self.max_cache = int(max_cache)
        self._lock = threading.RLock()
        self._cache = {}
        self._error = ""
        self._loaded = False
        self._pairs = {}
        self._enabled = False
        self._load_cache()
        self._load_settings()

    # ---------- 状态 / 设置
    @property
    def enabled(self):
        return bool(self._enabled)

    def available(self):
        for name in (MODEL_JA_EN, MODEL_EN_ZH):
            folder = self.models_dir / name
            if not all((folder / f).is_file() for f in MODEL_FILES):
                return False
            try:
                if (folder / "model.bin").stat().st_size < 50 * 1024 * 1024:
                    return False
            except OSError:
                return False
        try:
            import ctranslate2  # noqa: F401
            import sentencepiece  # noqa: F401
        except Exception:  # noqa: BLE001
            return False
        return True

    def status(self):
        return {
            "enabled": self.enabled,
            "available": self.available(),
            "loaded": self._loaded,
            "cache": len(self._cache),
            "model_dir": str(self.models_dir),
            "error": self._error,
        }

    def set_enabled(self, enabled):
        enabled = bool(enabled)
        if enabled and not self.available():
            raise TranslationError("翻译模型未安装或缺少 ctranslate2/sentencepiece")
        self._enabled = enabled
        self._save_settings()
        return self.status()

    # ---------- 翻译入口
    def translate_many(self, texts, limit=60):
        if not self.enabled:
            raise TranslationError("翻译未开启")
        if not isinstance(texts, (list, tuple)):
            raise TranslationError("texts 必须是列表")
        cleaned = []
        for text in list(texts)[:limit]:
            value = _SPACE_RE.sub(" ", str(text or "")).strip()
            if len(value) > 220:
                value = value[:220]
            cleaned.append(value)
        if not cleaned:
            return []

        with self._lock:
            if not self.available():
                raise TranslationError("翻译模型未安装或缺少运行库")
            try:
                self._ensure_loaded()
                result = self._translate_locked(cleaned)
                self._error = ""
                return result
            except TranslationError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._error = "%s: %s" % (type(exc).__name__, exc)
                LOG.warning("本地翻译失败: %s", self._error)
                raise TranslationError("本地翻译失败：" + str(exc)) from exc

    def _translate_locked(self, texts):
        out = [""] * len(texts)
        jobs = []  # (index, text, kind, cached)
        for i, text in enumerate(texts):
            if not text:
                out[i] = ""
                continue
            hit = self._cache.get(text)
            if hit:
                out[i] = hit
                continue
            kind = self._kind(text)
            if kind == "skip":
                out[i] = text
                continue
            jobs.append((i, text, kind))

        if not jobs:
            return out

        ja_jobs = [job for job in jobs if job[2] == "ja"]
        en_jobs = [job for job in jobs if job[2] == "en"]

        ja_en = {}
        if ja_jobs:
            translated = self._batch([job[1] for job in ja_jobs], MODEL_JA_EN)
            for job, value in zip(ja_jobs, translated):
                ja_en[job[0]] = value

        en_inputs = [job[1] for job in en_jobs] + [ja_en[job[0]] for job in ja_jobs]
        zh_values = self._batch(en_inputs, MODEL_EN_ZH) if en_inputs else []
        en_count = len(en_jobs)
        for job, value in zip(en_jobs, zh_values[:en_count]):
            out[job[0]] = self._clean(value, job[1])
        for job, value in zip(ja_jobs, zh_values[en_count:]):
            out[job[0]] = self._clean(value, job[1])

        changed = False
        for i, text, _kind in jobs:
            value = out[i]
            if value and value != text:
                self._cache[text] = value
                changed = True
        if changed:
            self._trim_cache()
            self._save_cache()
        return out

    def _batch(self, texts, model_name):
        if not texts:
            return []
        translator, source_spm, target_spm, vocab = self._pairs[model_name]
        batch = []
        for text in texts:
            pieces = source_spm.encode(text, out_type=str)
            tokens = [p if (not vocab or p in vocab) else "<unk>" for p in pieces]
            tokens.append("</s>")
            batch.append(tokens)
        results = translator.translate_batch(
            batch,
            beam_size=4,
            max_batch_size=16,
            batch_type="examples",
            max_decoding_length=160,
        )
        decoded = []
        for item in results:
            tokens = item.hypotheses[0] if item.hypotheses else []
            tokens = [t for t in tokens if t not in _SPECIAL]
            decoded.append(target_spm.decode(tokens).strip())
        return decoded

    def _ensure_loaded(self):
        if self._loaded:
            return
        import ctranslate2
        import sentencepiece as spm

        pairs = {}
        for name in (MODEL_JA_EN, MODEL_EN_ZH):
            folder = self.models_dir / name
            # sentencepiece 在 Windows 上对非 ASCII 路径会读失败（项目路径可能含中文），
            # 直接用模型字节初始化，绕开文件路径。
            source = spm.SentencePieceProcessor(model_proto=(folder / "source.spm").read_bytes())
            target = spm.SentencePieceProcessor(model_proto=(folder / "target.spm").read_bytes())
            vocab = _read_vocab(folder / "shared_vocabulary.json")
            try:
                translator = ctranslate2.Translator(
                    str(folder), device="cpu", compute_type="int8",
                    inter_threads=1, intra_threads=2,
                )
            except Exception:  # noqa: BLE001
                translator = ctranslate2.Translator(
                    str(folder), device="cpu", compute_type="float32",
                    inter_threads=1, intra_threads=2,
                )
            pairs[name] = (translator, source, target, vocab)
        self._pairs = pairs
        self._loaded = True
        LOG.info("本地翻译模型已加载：%s", self.models_dir)

    # ---------- 语言判断 / 清洗
    @staticmethod
    def _kind(text):
        if _KANA_RE.search(text):
            return "ja"
        if _CJK_RE.search(text):
            # 没有假名时按中文处理，避免把中文标题再翻一遍。
            return "skip"
        if _ASCII_RE.search(text):
            return "en"
        return "skip"

    @staticmethod
    def _clean(value, original):
        value = _SPACE_RE.sub(" ", str(value or "")).strip()
        for token in ("</s>", "<s>", "<pad>", "<unk>"):
            value = value.replace(token, "")
        value = value.strip(" \"'“”‘’")
        return value if value and value != original else original

    # ---------- 缓存 / 设置
    def _load_cache(self):
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._cache = {str(k): str(v) for k, v in data.items() if k and v}
        except (OSError, ValueError):
            self._cache = {}

    def _save_cache(self):
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self._cache, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.cache_path)
        except OSError:
            LOG.warning("翻译缓存写入失败", exc_info=True)

    def _trim_cache(self):
        if len(self._cache) <= self.max_cache:
            return
        keep = list(self._cache.items())[-self.max_cache:]
        self._cache = dict(keep)

    def _load_settings(self):
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self._enabled = bool(data.get("enabled")) if isinstance(data, dict) else False
        except (OSError, ValueError):
            self._enabled = False

    def _save_settings(self):
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.settings_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"enabled": self._enabled}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.settings_path)
        except OSError:
            LOG.warning("翻译设置写入失败", exc_info=True)


def _read_vocab(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if isinstance(data, dict):
        return set(data.keys())
    if isinstance(data, list):
        return {str(item) for item in data}
    return set()
