"""Story #13: the sentiment classifiers (no model is downloaded: the pipeline is mocked)."""
import pytest

from app.analysis import classifiers
from app.analysis.classifiers import (
    ClassifierLoadError,
    LexiconClassifier,
    TransformersClassifier,
    get_classifier,
    map_label,
)
from app.config import Settings
from app.models import SentimentLabel as L


# Lexicon -------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("I love it, the app is great and fast", L.positive),
        ("Terrible, it keeps crashing. Worst app", L.negative),
        ("I opened the app on Tuesday", L.neutral),
        ("This is not good", L.negative),  # negation flips the word
        ("not bad at all", L.positive),
        ("Aplicația este foarte bună, recomand", L.positive),
        ("Foarte prost și lent", L.negative),
        ("", L.neutral),
    ],
)
def test_lexicon_labels(text, expected):
    [p] = LexiconClassifier().classify([text])
    assert p.label == expected
    assert 0.0 <= p.confidence <= 1.0


def test_lexicon_confidence_stays_in_range_and_grows_with_evidence():
    weak, strong = LexiconClassifier().classify(["good", "good great excellent amazing awesome love perfect best"])
    assert 0.5 < weak.confidence < strong.confidence <= 0.95


def test_lexicon_rating_is_a_hint():
    clf = LexiconClassifier()
    assert clf.classify(["it is an app"], [5])[0].label == L.positive
    assert clf.classify(["it is an app"], [1])[0].label == L.negative
    assert clf.classify(["it is an app"], [3])[0].label == L.neutral
    assert clf.classify(["it is an app"], [None])[0].label == L.neutral
    assert clf.classify(["terrible bad awful"], [5])[0].label == L.negative  # the text outweighs the rating


def test_lexicon_keeps_order_and_length():
    out = LexiconClassifier().classify(["good", "bad", "table"])
    assert [p.label for p in out] == [L.positive, L.negative, L.neutral]
    assert LexiconClassifier().classify([]) == []


# Label mapping -------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw, expected",
    [("positive", L.positive), ("Negative", L.negative), ("NEUTRAL", L.neutral), ("POS", L.positive),
     ("LABEL_0", L.negative), ("label_1", L.neutral), ("LABEL_2", L.positive), (" Positive ", L.positive)],
)
def test_map_label(raw, expected):
    assert map_label(raw) is expected


def test_map_label_rejects_unknown():
    with pytest.raises(ValueError):
        map_label("5 stars")


# Transformers (pipeline mocked) ----------------------------------------------------------------

def fake_pipeline(outputs):
    calls = []

    def pipe(texts, **kwargs):
        calls.append((texts, kwargs))
        return outputs

    pipe.calls = calls
    return pipe


def test_transformers_maps_pipeline_output(monkeypatch):
    clf = TransformersClassifier("some/model")
    pipe = fake_pipeline([{"label": "LABEL_2", "score": 0.93}, {"label": "negative", "score": 1.0000001}, {"label": "Neutral", "score": 0.4}])
    monkeypatch.setattr(clf, "_load", lambda: pipe)
    out = clf.classify(["a", "b", "c"])
    assert [(p.label, p.confidence) for p in out] == [(L.positive, 0.93), (L.negative, 1.0), (L.neutral, 0.4)]
    assert pipe.calls[0][1]["truncation"] is True  # long reviews are cut, not an error


def test_transformers_accepts_top_k_style_output_and_loads_once(monkeypatch):
    clf = TransformersClassifier("some/model")
    loads = []
    pipe = fake_pipeline([[{"label": "negative", "score": 0.2}, {"label": "positive", "score": 0.8}]])
    monkeypatch.setattr(clf, "_load", lambda: loads.append(1) or pipe)
    assert clf.classify(["x"])[0].label == L.positive
    clf.classify(["y"])
    assert loads == [1]


def test_transformers_load_failure_is_a_classifier_load_error(monkeypatch):
    clf = TransformersClassifier("some/model")

    def fail():
        raise OSError("no network")

    monkeypatch.setattr(clf, "_load", fail)
    with pytest.raises(ClassifierLoadError, match="some/model"):
        clf.classify(["x"])


# Backend choice --------------------------------------------------------------------------------

def choose(monkeypatch, backend, *, transformers_installed=False):
    get_classifier.cache_clear()
    monkeypatch.setattr(classifiers, "get_settings", lambda: Settings(sentiment_backend=backend, sentiment_model="m/x"))
    monkeypatch.setattr(classifiers.importlib.util, "find_spec", lambda name: object() if transformers_installed else None)
    try:
        return get_classifier()
    finally:
        get_classifier.cache_clear()


def test_backend_lexicon(monkeypatch):
    assert isinstance(choose(monkeypatch, "lexicon", transformers_installed=True), LexiconClassifier)


def test_backend_transformers_uses_the_configured_model(monkeypatch):
    clf = choose(monkeypatch, "Transformers")
    assert isinstance(clf, TransformersClassifier) and clf.model_name == "m/x"  # lazy: nothing is loaded yet


def test_backend_auto_picks_what_is_installed(monkeypatch):
    assert isinstance(choose(monkeypatch, "auto"), LexiconClassifier)
    assert isinstance(choose(monkeypatch, "auto", transformers_installed=True), TransformersClassifier)


def test_unknown_backend_is_an_error(monkeypatch):
    with pytest.raises(ValueError, match="SENTIMENT_BACKEND"):
        choose(monkeypatch, "magic")


def test_classifier_is_cached(monkeypatch):
    get_classifier.cache_clear()
    monkeypatch.setattr(classifiers, "get_settings", lambda: Settings(sentiment_backend="lexicon"))
    try:
        assert get_classifier() is get_classifier()
    finally:
        get_classifier.cache_clear()
