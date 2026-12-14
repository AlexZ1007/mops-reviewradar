"""Sentiment classifiers behind one small interface (story #13).

`LexiconClassifier` needs nothing extra and is used for local development and demos.
`TransformersClassifier` runs a Hugging Face model; torch/transformers are imported lazily, only
when the first review is classified, so they are optional (dependency group `ml`).
"""
import importlib.util
import re
import threading
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from app.config import get_settings
from app.models import SentimentLabel


@dataclass(frozen=True)
class Prediction:
    label: SentimentLabel
    confidence: float  # 0..1


class ClassifierLoadError(RuntimeError):
    """The model could not be loaded: no review can be classified, so the whole job fails."""


class SentimentClassifier(Protocol):
    model_name: str

    def classify(self, texts: list[str], ratings: list[int | None] | None = None) -> list[Prediction]:
        """One prediction per text, in order. `ratings` (1-5, or None) is an optional hint some classifiers use."""
        ...


# Lexicon -----------------------------------------------------------------------------------

POSITIVE_WORDS = frozenset(
    """good great excellent amazing awesome love loved loving like liked nice perfect fantastic wonderful
    best easy fast helpful useful smooth reliable happy recommend enjoy enjoyed brilliant superb intuitive
    bun bine excelent minunat super perfect frumos rapid util multumit recomand grozav""".split()
)
NEGATIVE_WORDS = frozenset(
    """bad terrible awful horrible hate hated worst slow broken bug bugs crash crashes crashed useless poor
    disappointing disappointed annoying difficult confusing expensive buggy fail failed fails problem problems
    rau groaznic prost lent incet stricat eroare probleme nemultumit dezamagit scump inutil""".split()
)
NEGATIONS = frozenset("not no never isnt dont doesnt wasnt cant wont nu niciodata".split())
_WORD = re.compile(r"[a-zà-ÿăâîșşțţ']+", re.IGNORECASE)


class LexiconClassifier:
    """Counts positive and negative words (a negation right before a word flips it); a rating nudges the score."""

    model_name = "lexicon-v1"

    def classify(self, texts: list[str], ratings: list[int | None] | None = None) -> list[Prediction]:
        ratings = ratings or [None] * len(texts)
        return [self._one(text, rating) for text, rating in zip(texts, ratings, strict=True)]

    @staticmethod
    def _one(text: str, rating: int | None) -> Prediction:
        words = [w.replace("'", "") for w in _WORD.findall(text.lower())]
        score = 0.0
        for i, word in enumerate(words):
            value = 1.0 if word in POSITIVE_WORDS else -1.0 if word in NEGATIVE_WORDS else 0.0
            if value and i > 0 and words[i - 1] in NEGATIONS:
                value = -value
            score += value
        if rating is not None:
            score += {1: -2.0, 2: -1.0, 3: 0.0, 4: 1.0, 5: 2.0}.get(rating, 0.0)
        if score > 0:
            return Prediction(SentimentLabel.positive, min(0.95, 0.55 + 0.1 * score))
        if score < 0:
            return Prediction(SentimentLabel.negative, min(0.95, 0.55 - 0.1 * score))
        return Prediction(SentimentLabel.neutral, 0.5)


# Hugging Face ------------------------------------------------------------------------------

_LABELS = {
    "negative": SentimentLabel.negative, "neg": SentimentLabel.negative, "label_0": SentimentLabel.negative,
    "neutral": SentimentLabel.neutral, "neu": SentimentLabel.neutral, "label_1": SentimentLabel.neutral,
    "positive": SentimentLabel.positive, "pos": SentimentLabel.positive, "label_2": SentimentLabel.positive,
}


def map_label(raw: str) -> SentimentLabel:
    """Model output label -> our enum, case-insensitive; `LABEL_0/1/2` mean negative/neutral/positive."""
    try:
        return _LABELS[raw.strip().lower()]
    except KeyError:
        raise ValueError(f"Unknown sentiment label from model: {raw!r}") from None


class TransformersClassifier:
    MAX_TOKENS = 512

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        self._pipe = None
        self._lock = threading.Lock()

    def _load(self):  # pragma: no cover - downloads and loads a real model
        from transformers import pipeline

        return pipeline("text-classification", model=self.model_name)

    def _pipeline(self):
        with self._lock:
            if self._pipe is None:
                try:
                    self._pipe = self._load()
                except Exception as e:
                    raise ClassifierLoadError(f"Could not load model {self.model_name}: {e}") from e
            return self._pipe

    def classify(self, texts: list[str], ratings: list[int | None] | None = None) -> list[Prediction]:
        results = self._pipeline()(texts, truncation=True, max_length=self.MAX_TOKENS)
        predictions = []
        for item in results:
            if isinstance(item, list):  # top_k models answer with one list of scores per text
                item = max(item, key=lambda s: s["score"])
            predictions.append(Prediction(map_label(item["label"]), max(0.0, min(1.0, float(item["score"])))))
        return predictions


@lru_cache
def get_classifier() -> SentimentClassifier:
    """The classifier chosen by SENTIMENT_BACKEND. Cached, so a loaded model is reused by every job."""
    settings = get_settings()
    backend = settings.sentiment_backend.lower()
    if backend == "auto":
        backend = "transformers" if importlib.util.find_spec("transformers") else "lexicon"
    if backend == "transformers":
        return TransformersClassifier(settings.sentiment_model)
    if backend == "lexicon":
        return LexiconClassifier()
    raise ValueError(f"Unknown SENTIMENT_BACKEND: {settings.sentiment_backend!r}")
