from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.models import Status


class HealthCheck(BaseModel):
    status: str = "OK"


class DocumentUploadResponse(BaseModel):
    document_id: UUID
    status: Status


class DocumentStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: UUID
    status: Status
    file_type: str
    created_at: datetime


class SearchRequest(BaseModel):
    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ]
    top_k: Annotated[int, Field(ge=1, le=50)] = 5
    file_type: str | None = None
    document_id: UUID | None = None


class SearchResultItem(BaseModel):
    chunk_id: int
    document_id: UUID
    chunk_index: int
    content: str
    distance: float
    file_type: str
    meta_data: dict[str, object]
    created_at: datetime
    download_url: str


class SearchResponse(BaseModel):
    results: list[SearchResultItem]
