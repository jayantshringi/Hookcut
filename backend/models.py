"""Shared Pydantic data models for the Hookcut Python backend."""

from __future__ import annotations

from pydantic import BaseModel, Field


class WordTimestamp(BaseModel):
    text: str
    start: float
    end: float
    probability: float = 1.0


class TranscriptSegment(BaseModel):
    start: float
    end: float
    text: str
    words: list[WordTimestamp] = Field(default_factory=list)


class Transcript(BaseModel):
    video_id: str
    language: str
    duration_sec: float
    segments: list[TranscriptSegment]
    words: list[WordTimestamp] = Field(default_factory=list)


class ClipCandidate(BaseModel):
    start: float = Field(..., description="Start timestamp in seconds from transcript")
    end: float = Field(..., description="End timestamp in seconds from transcript")
    title: str = Field(..., description="Catchy clip title (max 70 chars)")
    hook: str = Field(..., description="Opening hook line in the first 3 seconds")
    reason: str = Field(..., description="Why this clip is engaging as a standalone short")
    hashtags: list[str] = Field(..., description="5-8 relevant hashtags")
    viral_score: int = Field(..., ge=1, le=100, description="Strict viral score 1-100")


class ClipListResponse(BaseModel):
    clips: list[ClipCandidate]
