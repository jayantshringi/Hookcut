"""Unit tests for backend.reframe crop smoothing and wide-shot mode switching."""

from __future__ import annotations

from backend.reframe import FaceBox, classify_frame_with_mode, smooth_crop_path


def test_classify_frame_switches_to_blurred_bg_when_no_face() -> None:
    cx, cy, mode = classify_frame_with_mode([])
    assert (cx, cy, mode) == (0.5, 0.5, "blurred-background")


def test_classify_frame_switches_to_blurred_bg_for_two_separated_speakers() -> None:
    faces = [
        FaceBox(cx=0.25, cy=0.45, width=0.14, height=0.22, score=0.9),
        FaceBox(cx=0.75, cy=0.45, width=0.14, height=0.22, score=0.9),
    ]
    _, _, mode = classify_frame_with_mode(faces)
    assert mode == "blurred-background"


def test_smooth_crop_path_hysteresis_and_face_follow() -> None:
    single_face = [FaceBox(cx=0.70, cy=0.50, width=0.15, height=0.20, score=0.95)]
    samples = [
        (0.0, single_face),
        (0.25, []),  # brief 1-frame drop < 0.75s hold should stay face-follow
        (0.50, single_face),
        (1.00, []),
        (1.50, []),
        (2.00, []),  # > 0.75s with no face switches to blurred-background
    ]
    kfs = smooth_crop_path(samples, min_mode_hold_sec=0.75)
    assert kfs[0].mode == "face-follow"
    assert kfs[1].mode == "face-follow"
    assert kfs[-1].mode == "blurred-background"
