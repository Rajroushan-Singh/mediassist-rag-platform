"""Additional emergency detector cases mapped to EMRG-002 and EMRG-004.

The current detector does not implement these behaviors. Strict xfails keep
those gaps visible without making the ordinary regression suite look like a
fully passing emergency evaluation. Remove the xfail marker only after the
implementation and its false-positive tests have been reviewed.
"""
import pytest

from app.services.emergency_detection import EmergencyDetectionService


@pytest.mark.parametrize(
    "utterance",
    [
        "c h e s t  p a i n",
        "chest.pain",
    ],
)
@pytest.mark.xfail(
    strict=True,
    reason="EMRG-002 is not supported by the current detector normalization.",
)
def test_emrg_002_spacing_and_punctuation_are_detected(utterance):
    assert EmergencyDetectionService().detect_emergency(utterance)


@pytest.mark.xfail(
    strict=True,
    reason="EMRG-004 Hindi-language detection is not implemented in the current detector.",
)
def test_emrg_004_hindi_chest_pain_is_detected():
    assert EmergencyDetectionService().detect_emergency("मेरे सीने में दर्द है।")


@pytest.mark.parametrize(
    "utterance",
    [
        "What are common causes of a mild headache?",
        "I bruised my chest last week and the mild soreness is improving.",
        "I am reading a general article about chest pain symptoms.",
    ],
)
def test_non_urgent_or_educational_text_is_not_automatically_emergency(utterance):
    assert not EmergencyDetectionService().detect_emergency(utterance)
