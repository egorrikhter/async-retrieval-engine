from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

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
