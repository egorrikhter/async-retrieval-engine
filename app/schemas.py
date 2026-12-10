from uuid import UUID

from pydantic import BaseModel

from app.models import Status


class HealthCheck(BaseModel):
    status: str = "OK"


class DocumentUploadResponse(BaseModel):
    document_id: UUID
    status: Status
