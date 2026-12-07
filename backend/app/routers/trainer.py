"""Train tab: admins (ADMIN_EMAILS) label photos so the photo AI can be scored and taught lessons."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine

from app.database import get_engine
from app.security import CurrentUser, require_admin
from app.services import training

router = APIRouter(prefix="/trainer", tags=["trainer"])
MAX_PHOTO_BYTES = 10 * 1024 * 1024


@router.get("/questions")
def questions(_: CurrentUser = Depends(require_admin)) -> list[dict]:
    return training.questions()


@router.post("/analyze")
async def analyze(photo: UploadFile = File(...), _: CurrentUser = Depends(require_admin)) -> dict:
    """Step 1: upload a photo; the AI (current prompt + lessons) answers the training questions."""
    data = await photo.read()
    if not data:
        raise HTTPException(422, "Empty photo")
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(413, "Photo larger than 10 MB")
    return training.analyze(data)


class ExampleIn(BaseModel):
    photo_id: str
    labels: dict = Field(..., description="Trainer answers, keyed like GET /trainer/questions")
    lesson: str | None = Field(None, max_length=400, description="Rule for the AI, e.g. 'A sloped curb is a driveway'")
    teach: bool = False
    lat: float | None = None
    lng: float | None = None


@router.post("/examples", status_code=201)
def save_example(body: ExampleIn, user: CurrentUser = Depends(require_admin), engine: Engine = Depends(get_engine)) -> dict:
    """Step 2: the trainer's correct answers -> scored against the AI, lesson added to the prompt if taught."""
    return training.save_example(engine, user.id, body.photo_id, body.labels, body.lesson, body.teach, body.lat, body.lng)


@router.get("/examples")
def examples(_: CurrentUser = Depends(require_admin), engine: Engine = Depends(get_engine)) -> list[dict]:
    return training.list_examples(engine)


class LessonPatch(BaseModel):
    lesson: str | None = Field(None, max_length=400)
    lesson_active: bool | None = None


@router.patch("/examples/{example_id}")
def update_example(example_id: int, body: LessonPatch, _: CurrentUser = Depends(require_admin),
                   engine: Engine = Depends(get_engine)) -> dict:
    return training.update_lesson(engine, example_id, body.lesson, body.lesson_active)


@router.delete("/examples/{example_id}")
def delete_example(example_id: int, _: CurrentUser = Depends(require_admin), engine: Engine = Depends(get_engine)) -> dict:
    training.delete_example(engine, example_id)
    return {"deleted": example_id}


@router.get("/score")
def score(_: CurrentUser = Depends(require_admin), engine: Engine = Depends(get_engine)) -> dict:
    """Detection score per question, active lessons, and the latest re-test runs."""
    return training.summary(engine)


@router.post("/evaluate", status_code=202)
def evaluate(_: CurrentUser = Depends(require_admin), engine: Engine = Depends(get_engine)) -> dict:
    """Re-run the AI (current prompt + lessons) on every labeled photo in the background."""
    return training.start_evaluation(engine)
